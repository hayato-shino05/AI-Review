import asyncio
import contextlib
import hashlib
import json
import os
import stat

from pr_agent.algo.ai_handlers.cloud_auth import (
    AWS_CREDENTIAL_CHAIN_ENV_VARS,
    AWS_REQUEST_ENDPOINT_ENV_VARS,
    AWS_REQUEST_PROVIDERS,
    _google_cloud_sdk,
)
from pr_agent.algo.ai_handlers.litellm_helpers import _close_stream
from pr_agent.log import get_logger

AWS_PROVIDER_CALL_FALLBACK_MESSAGE = (
    "AWS provider call failed with ambient credentials; retrying with static credentials"
)


class AWSMixin:
    @staticmethod
    def _snapshot_vertex_credentials() -> tuple[str | None, str | None]:
        """Capture explicit Vertex credentials before another request can change their environment."""
        vertex_credentials = os.environ.get("VERTEXAI_CREDENTIALS")
        if vertex_credentials and not os.path.isfile(vertex_credentials):
            try:
                parsed_credentials = json.loads(vertex_credentials)
            except (json.JSONDecodeError, TypeError):
                pass
            else:
                if isinstance(parsed_credentials, dict):
                    return vertex_credentials, None
                return None, "ValueError"

        credentials_path = vertex_credentials or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        if not credentials_path:
            return None, None
        cloud_sdk = None if vertex_credentials else _google_cloud_sdk()
        # Match Google Auth's exact-path exception so the captured SDK
        # resource project remains distinct from the billing quota project.
        if cloud_sdk is not None and credentials_path == cloud_sdk.get_application_default_credentials_path():
            return None, None
        try:
            with open(credentials_path, encoding="utf-8") as credentials_file:
                return credentials_file.read(), None
        except OSError as e:
            return None, type(e).__name__

    @staticmethod
    def _resolve_aws_region(settings) -> str | None:
        """Resolve the AWS region from the environment and the configured aws settings."""
        return (
            os.environ.get("AWS_REGION_NAME")
            or settings.get("aws.AWS_REGION_NAME", None)
            or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION")
        )

    def _initialize_aws_request_credentials(self, settings) -> None:
        """Capture request-local credentials and synchronously resolve the opted-in AWS provider chain."""
        use_imds = os.environ.get("AWS_USE_IMDS", "").strip().lower() in ("1", "true", "yes")
        self._aws_use_imds = use_imds
        self._aws_credential_chain_environment = {
            variable: os.environ.get(variable)
            for variable in AWS_CREDENTIAL_CHAIN_ENV_VARS
        }
        request_region = self._resolve_aws_region(settings)
        ambient_access_key = os.environ.get("AWS_ACCESS_KEY_ID")
        ambient_secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY")
        if bool(ambient_access_key) != bool(ambient_secret_key):
            self._aws_environment_credentials_incomplete = True
        elif ambient_access_key and ambient_secret_key:
            self._aws_environment_creds = {
                "aws_access_key_id": ambient_access_key,
                "aws_secret_access_key": ambient_secret_key,
                # Prevent LiteLLM from falling back to a later ambient STS token.
                # Only the opted-in boto3 chain recognizes the SECURITY alias;
                # native LiteLLM's explicit keypair path uses SESSION alone.
                "aws_session_token": (
                    (os.environ.get("AWS_SECURITY_TOKEN") or os.environ.get("AWS_SESSION_TOKEN"))
                    if use_imds else os.environ.get("AWS_SESSION_TOKEN")
                ) or "",
            }
            if request_region:
                self._aws_environment_creds["aws_region_name"] = request_region

        static_access_key = settings.get("aws.AWS_ACCESS_KEY_ID", None)
        if static_access_key:
            static_secret_key = settings.get("aws.AWS_SECRET_ACCESS_KEY", None)
            static_region = settings.get("aws.AWS_REGION_NAME", None)
            if not (static_secret_key and static_region):
                if not use_imds:
                    raise ValueError("AWS credentials are incomplete")
                get_logger().warning(
                    "AWS_USE_IMDS is set but configured static AWS credentials are incomplete; "
                    "no static fallback is available"
                )
            if static_secret_key and static_region:
                self._aws_static_creds = {
                    "aws_access_key_id": static_access_key,
                    "aws_secret_access_key": static_secret_key,
                    # LiteLLM falls back to AWS_SESSION_TOKEN only when this value is None.
                    # An empty token keeps long-lived static keys isolated from ambient STS credentials.
                    "aws_session_token": settings.get("aws.AWS_SESSION_TOKEN", None) or "",
                    "aws_region_name": static_region,
                }

        if not use_imds:
            self._aws_active_creds = dict(self._aws_static_creds or self._aws_environment_creds or {})
            return

        if not (ambient_access_key or ambient_secret_key):
            self._aws_credential_chain_files = self._snapshot_aws_credential_chain_files()
        self._aws_region_name = request_region
        self._initialize_aws_imds_credentials()

    def _initialize_aws_imds_credentials(self) -> bool:
        """Resolve ambient AWS credentials during handler initialization without changing process credentials."""
        import boto3
        import botocore.exceptions

        self._validate_aws_credential_chain_environment()
        region = self._aws_region_name
        if self._aws_environment_credentials_incomplete:
            if not self._aws_static_creds:
                raise ValueError("AWS environment credentials are incomplete")
            self._activate_static_aws_fallback()
            get_logger().warning(
                "AWS_USE_IMDS: ambient credentials are incomplete; using static credentials"
            )
            return False
        try:
            session_kwargs = {}
            if self._aws_environment_creds:
                session_kwargs = {
                    "aws_access_key_id": self._aws_environment_creds["aws_access_key_id"],
                    "aws_secret_access_key": self._aws_environment_creds["aws_secret_access_key"],
                }
                if self._aws_environment_creds.get("aws_session_token"):
                    session_kwargs["aws_session_token"] = self._aws_environment_creds["aws_session_token"]
                if region:
                    session_kwargs["region_name"] = region
            elif os.environ.get("AWS_ACCESS_KEY_ID") or os.environ.get("AWS_SECRET_ACCESS_KEY"):
                raise ValueError("Refusing live AWS credential environment fallback")
            session = boto3.Session(**session_kwargs)
            if not self._aws_environment_creds:
                self._bind_aws_workload_token_sources(session)
            if not self._aws_environment_creds and self._aws_profile_uses_credential_process(session):
                if not self._aws_static_creds:
                    raise ValueError("AWS credential_process is incompatible with request isolation")
                self._activate_static_aws_fallback()
                get_logger().warning(
                    "AWS_USE_IMDS: credential_process is incompatible with request isolation; "
                    "using static credentials"
                )
                return False
            if not region:
                try:
                    region = session.region_name
                except Exception as e:
                    get_logger().warning(f"AWS_USE_IMDS: failed to resolve region via boto3: {type(e).__name__}")
            creds = session.get_credentials()
            if creds:
                frozen_credentials = creds.get_frozen_credentials()
                self._validate_aws_credential_chain_environment()
                self._aws_boto3_creds = creds
                self._aws_active_creds = self._aws_request_params_from_frozen(frozen_credentials, region)
                self._aws_imds_mode = True
                get_logger().info("Using ambient AWS credentials from IMDS/task-role/IRSA")
            else:
                get_logger().warning(
                    "AWS_USE_IMDS is set but boto3 found no credentials; falling through to static keys"
                )
        except (botocore.exceptions.BotoCoreError, botocore.exceptions.ClientError, OSError) as e:
            # Keep provider error text and traceback locals out of credential-resolution logs.
            get_logger().error(
                "AWS_USE_IMDS: failed to resolve credentials via boto3; falling through to static keys: "
                f"{type(e).__name__}"
            )

        if not region:
            get_logger().warning("AWS_USE_IMDS: could not determine AWS region; set AWS_REGION_NAME explicitly")
        if not self._aws_imds_mode and self._aws_static_creds:
            self._activate_static_aws_fallback()
            get_logger().info("AWS_USE_IMDS: IMDS resolution failed; using static credentials")
        return self._aws_imds_mode

    def _bind_aws_workload_token_sources(self, session) -> None:
        """Bind token selectors without freezing deployment-owned token rotation."""
        from botocore.credentials import AssumeRoleWithWebIdentityProvider, ContainerProvider

        environment = {
            key: value for key, value in self._aws_credential_chain_environment.items() if value is not None
        }
        resolver = session._session.get_component("credential_provider")
        # Adapt only this session's botocore providers. Its EcsContainer role
        # sourcer shares the container provider; nested web identity profiles
        # already disable environment selection in botocore 1.43.x.
        for provider in resolver.providers:
            if isinstance(provider, ContainerProvider):
                provider._environ = dict(environment)
            elif isinstance(provider, AssumeRoleWithWebIdentityProvider) and not provider._disable_env_vars:
                values = {
                    key: environment[variable]
                    for key, variable in provider._CONFIG_TO_ENV_VAR.items() if variable in environment
                }

                def get_env_config(key, values=values):
                    return values.get(key)

                provider._get_env_config = get_env_config

    @staticmethod
    def _aws_profile_uses_credential_process(session) -> bool:
        """Return whether the selected boto3 profile chain executes a credential process."""
        profile_name = getattr(session, "profile_name", None)
        botocore_session = getattr(session, "_session", None)
        full_config = getattr(botocore_session, "full_config", None)
        if not isinstance(profile_name, str) or not isinstance(full_config, dict):
            return False

        profiles = full_config.get("profiles", {})
        visited_profiles = set()
        while profile_name and profile_name not in visited_profiles:
            visited_profiles.add(profile_name)
            profile = profiles.get(profile_name, {})
            if not isinstance(profile, dict):
                return False
            if profile.get("credential_process"):
                return True
            profile_name = profile.get("source_profile")
        return False

    @staticmethod
    def _aws_request_params_from_frozen(frozen, region) -> dict:
        """Convert a botocore credential snapshot to LiteLLM request parameters."""
        params = {
            "aws_access_key_id": frozen.access_key,
            "aws_secret_access_key": frozen.secret_key,
            "aws_session_token": frozen.token or "",
        }
        if region:
            params["aws_region_name"] = region
        return params

    def _read_aws_frozen_credentials(self, credentials):
        """Serialize SDK refreshes without modifying handler request state."""
        try:
            with self._aws_refresh_lock:
                self._validate_aws_credential_chain_environment()
                frozen = credentials.get_frozen_credentials()
                self._validate_aws_credential_chain_environment()
                return frozen
        except Exception as error:
            # Keep worker errors observable after cancellation without exposing
            # provider details or replacing SDK errors when logging fails.
            with contextlib.suppress(Exception):
                get_logger().error(f"AWS credential refresh failed: {type(error).__name__}")
            raise

    async def _refresh_aws_imds_credentials(self) -> bool:
        """Refresh ambient AWS credentials from boto3 provider chain. Called before each Bedrock call
        to avoid serving stale credentials from long-lived processes (EC2 roles rotate every ~6h).

        Uses the credentials object stored during initial ambient resolution rather than creating a new boto3.Session.

        Returns True on success, False on failure (caller should trigger static fallback)."""
        import botocore.exceptions
        try:
            if self._aws_boto3_creds is None:
                get_logger().warning("IMDS credential refresh: no boto3 credentials object stored")
                return False
            region = self._aws_active_creds.get("aws_region_name")
            frozen_credentials = await asyncio.to_thread(self._read_aws_frozen_credentials, self._aws_boto3_creds)
            params = self._aws_request_params_from_frozen(frozen_credentials, region)
        except (botocore.exceptions.BotoCoreError, botocore.exceptions.ClientError, OSError):
            # ClientError (STS/AssumeRole failures) is not a BotoCoreError subclass.
            return False
        # Commit only the uncancelled caller's result under the async lock.
        # Recheck after resumption without turning trust failures into fallback.
        self._validate_aws_credential_chain_environment()
        self._aws_active_creds = params
        return True

    def _activate_static_aws_fallback(self):
        """Select static request credentials instead of the ambient AWS chain.

        Each caller reports its own reason at its own level: the reasons differ per call
        site, and reporting from here would name this helper as the record source.
        """
        self._aws_active_creds = dict(self._aws_static_creds)
        self._aws_imds_fell_back = True

    def _validate_aws_credential_chain_environment(self) -> None:
        """Reject credential-chain selectors changed after this handler was initialized."""
        if any(
            os.environ.get(variable) != value
            for variable, value in self._aws_credential_chain_environment.items()
        ):
            raise ValueError("Refusing changed AWS credential-chain environment")
        if (
            self._aws_credential_chain_files
            and self._snapshot_aws_credential_chain_files() != self._aws_credential_chain_files
        ):
            raise ValueError("Refusing changed AWS credential-chain file")

    def _validate_aws_request_endpoint_environment(self) -> None:
        """Reject AWS request endpoints changed after this handler was initialized."""
        if any(
            os.environ.get(variable) != self._aws_credential_chain_environment.get(variable)
            for variable in AWS_REQUEST_ENDPOINT_ENV_VARS
        ):
            raise ValueError("Refusing changed AWS request endpoint environment")

    @staticmethod
    def _original_ec2_credential_file_path() -> str | None:
        """Return the path that botocore's OriginalEC2Provider would read."""
        if original_ec2_credentials := os.environ.get("AWS_CREDENTIAL_FILE"):
            return os.path.abspath(os.path.expanduser(original_ec2_credentials))
        return None

    @classmethod
    def _aws_credential_chain_file_paths(cls) -> tuple[str, ...]:
        """Return credential files that boto3 may read for this handler."""
        home = os.path.expanduser("~")
        paths = []
        for variable, default_path in (
            ("AWS_SHARED_CREDENTIALS_FILE", os.path.join(home, ".aws", "credentials")),
            ("AWS_CONFIG_FILE", os.path.join(home, ".aws", "config")),
        ):
            configured_path = os.environ.get(variable)
            if configured_path is None:
                paths.append(default_path)
            elif configured_path:
                paths.append(configured_path)
        boto_config = os.environ.get("BOTO_CONFIG")
        if boto_config is None:
            paths.extend(("/etc/boto.cfg", os.path.join(home, ".boto")))
        elif boto_config:
            paths.append(boto_config)
        normalized_paths = [
            os.path.abspath(os.path.expanduser(os.path.expandvars(path)))
            for path in paths
        ]
        if original_ec2_credentials := cls._original_ec2_credential_file_path():
            normalized_paths.append(original_ec2_credentials)
        return tuple(dict.fromkeys(normalized_paths))

    @staticmethod
    def _fingerprint_aws_credential_chain_file(path: str) -> tuple:
        """Return a stable fingerprint without retaining credential file contents."""
        try:
            if not stat.S_ISREG(os.stat(path).st_mode):
                return "nonfile",
            with open(path, "rb") as credential_file:
                return "file", hashlib.file_digest(credential_file, "sha256").hexdigest()
        except FileNotFoundError:
            return "missing",
        except OSError as error:
            return "error", type(error).__name__, error.errno

    @classmethod
    def _snapshot_aws_credential_chain_files(cls) -> dict:
        """Capture fingerprints for boto3 credential-chain files."""
        fingerprints = {
            path: cls._fingerprint_aws_credential_chain_file(path)
            for path in cls._aws_credential_chain_file_paths()
        }
        original_ec2_credentials = cls._original_ec2_credential_file_path()
        if original_ec2_credentials and fingerprints.get(original_ec2_credentials) == ("nonfile",):
            raise ValueError("AWS_CREDENTIAL_FILE must reference a regular file")
        return fingerprints

    @contextlib.asynccontextmanager
    async def _snapshot_aws_request_credentials(self, enabled, stream_cleanup=None):
        """Refresh off-loop and serialize this handler's AWS call and static fallback."""
        try:
            if not enabled:
                yield dict(self._aws_active_creds), False
                return
            async with self._aws_bedrock_lock:
                if not self._aws_imds_fell_back:
                    self._validate_aws_credential_chain_environment()
                    if (self._aws_imds_mode and not await self._refresh_aws_imds_credentials()
                            and self._aws_static_creds):
                        self._activate_static_aws_fallback()
                        get_logger().warning(AWS_PROVIDER_CALL_FALLBACK_MESSAGE)
                can_fallback = self._aws_imds_mode and not self._aws_imds_fell_back and bool(self._aws_static_creds)
                yield dict(self._aws_active_creds), can_fallback
        finally:
            if stream_cleanup is not None:
                # Close any queued stream after releasing the AWS lock; each snapshot dispatches at most one.
                for response in stream_cleanup:
                    await _close_stream(response)

    def _should_use_aws_imds(self, provider: str | None) -> bool:
        """Return whether this request needs SigV4 credentials from the ambient AWS chain."""
        if not getattr(self, "_aws_use_imds", False) or provider not in AWS_REQUEST_PROVIDERS:
            return False
        if provider not in ("bedrock", "bedrock_mantle"):
            return True
        provider_params = getattr(self, "_provider_request_params", {}).get(provider, {})
        provider_environment_api_keys = getattr(self, "_provider_environment_api_keys", {})
        return not (provider_params.get("api_key") or provider_environment_api_keys.get(provider))
