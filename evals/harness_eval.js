#!/usr/bin/env node
'use strict';

/**
 * Judged driver for the ai-review-pipeline accuracy suite.
 *
 * The engine's cli adapter cannot inject a judgeFn from CLI flags, so judged
 * cases must run through this driver. It loads evals/specs/ai-review-pipeline.json,
 * supplies a judgeFn that POSTs the engine-built judge prompt to the local
 * OpenAI-compatible gateway (credentials read from .secrets.toml [openai]),
 * and writes run artifacts (summary.json + metrics.json) under
 * evals/runs/<timestamp>/ in the same shape the engine's --diff compares.
 *
 * Usage:
 *   node evals/harness_eval.js [--suite ai-review-pipeline] [--spec <name>]
 *     [--judge-model <id>] [--runs-dir <dir>] [--no-save] [--json]
 */

const fs = require('fs');
const path = require('path');
const http = require('http');
const https = require('https');

const PROJECT_ROOT = process.env.AI_REVIEW_ROOT || '/opt/devbox/opt/AI-Review';
const ENGINE_RUNNER = '/opt/devbox/root/.claude/evals/runner.js';
const SPECS_DIR = path.join(PROJECT_ROOT, 'evals', 'specs');
const RUNS_DIR = path.join(PROJECT_ROOT, 'evals', 'runs');
const SECRETS_PATH = path.join(PROJECT_ROOT, '.secrets.toml');
const DEFAULT_JUDGE_MODEL = 'openrouter/nvidia/nemotron-3.5-lightning:free';
const JUDGE_ATTEMPTS = 3;
const JUDGE_BACKOFF_MS = 8000;

function parseArgs(argv) {
  const out = { suite: 'ai-review-pipeline', spec: null, judgeModel: process.env.JUDGE_MODEL || DEFAULT_JUDGE_MODEL, runsDir: RUNS_DIR, save: true, json: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const next = () => argv[++i];
    if (a === '--suite') out.suite = next();
    else if (a.startsWith('--suite=')) out.suite = a.slice(8);
    else if (a === '--spec') out.spec = next();
    else if (a.startsWith('--spec=')) out.spec = a.slice(7);
    else if (a === '--judge-model') out.judgeModel = next();
    else if (a.startsWith('--judge-model=')) out.judgeModel = a.slice(13);
    else if (a === '--runs-dir') out.runsDir = next();
    else if (a === '--no-save') out.save = false;
    else if (a === '--json') out.json = true;
    else if (a === '--help' || a === '-h') { console.log('usage: node evals/harness_eval.js [--suite name] [--spec name] [--judge-model id] [--runs-dir dir] [--no-save] [--json]'); process.exit(0); }
  }
  return out;
}

/** Read [openai] key + api_base from .secrets.toml without printing secrets. */
function loadGatewayConfig() {
  const toml = fs.readFileSync(SECRETS_PATH, 'utf8');
  const section = /\[openai\]([\s\S]*?)(?=\n\[|$)/.exec(toml);
  if (!section) throw new Error('[openai] section not found in .secrets.toml');
  const body = section[1];
  const key = /key\s*=\s*"([^"]+)"/.exec(body);
  const base = /api_base\s*=\s*"([^"]+)"/.exec(body);
  if (!key) throw new Error('[openai] key not found in .secrets.toml');
  return {
    apiKey: key[1],
    baseUrl: (base ? base[1] : 'http://127.0.0.1:20128/v1').replace(/\/+$/, ''),
  };
}

function postChat({ baseUrl, apiKey, model, prompt, timeoutMs }) {
  return new Promise((resolve, reject) => {
    const url = new URL(`${baseUrl}/chat/completions`);
    const payload = JSON.stringify({
      model,
      messages: [{ role: 'user', content: prompt }],
      temperature: 0,
    });
    const mod = url.protocol === 'https:' ? https : http;
    const req = mod.request({
      hostname: url.hostname,
      port: url.port || (url.protocol === 'https:' ? 443 : 80),
      path: url.pathname + url.search,
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${apiKey}`,
        'Content-Length': Buffer.byteLength(payload),
      },
      timeout: timeoutMs,
    }, (res) => {
      let body = '';
      res.on('data', (c) => { body += c; });
      res.on('end', () => resolve({ status: res.statusCode, body }));
    });
    req.on('timeout', () => { req.destroy(new Error('judge request timeout')); });
    req.on('error', reject);
    req.write(payload);
    req.end();
  });
}

/** Extract the first balanced {...} JSON object from arbitrary text. */
function extractFirstJson(text) {
  const start = text.indexOf('{');
  if (start === -1) return null;
  let depth = 0, inStr = false, esc = false;
  for (let i = start; i < text.length; i++) {
    const ch = text[i];
    if (inStr) {
      if (esc) esc = false;
      else if (ch === '\\') esc = true;
      else if (ch === '"') inStr = false;
      continue;
    }
    if (ch === '"') inStr = true;
    else if (ch === '{') depth++;
    else if (ch === '}') {
      depth--;
      if (depth === 0) {
        const raw = text.slice(start, i + 1);
        try { return JSON.parse(raw); } catch {}
        try { return JSON.parse(raw.replace(/,\s*([}\]])/g, '$1')); } catch {}
        return null;
      }
    }
  }
  return null;
}

function makeJudgeFn(gateway, model) {
  return async function judgeFn(prompt) {
    let lastError = 'judge failed';
    for (let attempt = 0; attempt < JUDGE_ATTEMPTS; attempt++) {
      try {
        const res = await postChat({ ...gateway, model, prompt, timeoutMs: 120000 });
        if (res.status < 200 || res.status >= 300) {
          lastError = `judge http ${res.status}: ${res.body.slice(0, 200)}`;
          if (attempt < JUDGE_ATTEMPTS - 1) { await new Promise(r => setTimeout(r, JUDGE_BACKOFF_MS)); continue; }
          throw new Error(lastError);
        }
        let data;
        try { data = JSON.parse(res.body); } catch { data = extractFirstJson(res.body); }
        const content = data && data.choices && data.choices[0] && data.choices[0].message && data.choices[0].message.content;
        if (typeof content !== 'string' || !content.trim()) {
          lastError = 'judge returned empty content';
          if (attempt < JUDGE_ATTEMPTS - 1) { await new Promise(r => setTimeout(r, JUDGE_BACKOFF_MS)); continue; }
          throw new Error(lastError);
        }
        const parsed = extractFirstJson(content) || {};
        const verdict = /^pass$/i.test(String(parsed.verdict || '')) ? 'pass' : 'fail';
        return { verdict, reason: String(parsed.reason || content.slice(0, 300)) };
      } catch (e) {
        lastError = e.message;
        if (attempt < JUDGE_ATTEMPTS - 1) await new Promise(r => setTimeout(r, JUDGE_BACKOFF_MS));
      }
    }
    throw new Error(`judge-fn exhausted retries: ${lastError}`);
  };
}

function stamp(date) {
  const p2 = n => String(n).padStart(2, '0');
  const d = date || new Date();
  return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}-${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}`;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const { executeSpec } = require(ENGINE_RUNNER);
  const specName = args.spec || args.suite;
  const specPath = path.join(SPECS_DIR, `${specName}.json`);
  const spec = JSON.parse(fs.readFileSync(specPath, 'utf8'));
  if (!spec.suite) spec.suite = specName;

  const gateway = loadGatewayConfig();
  const judgeFn = makeJudgeFn(gateway, args.judgeModel);
  console.error(`[harness_eval] suite=${spec.suite} judgeModel=${args.judgeModel} gateway=${gateway.baseUrl}`);

  const started = Date.now();
  const suite = await executeSpec(spec, PROJECT_ROOT, { judgeFn, judgeModel: args.judgeModel, timeoutMs: 180000 });
  const durationMs = Date.now() - started;

  const stats = suite.stats || { total: 0, passed: 0, failed: 0 };
  const scorecard = {
    timestamp: new Date().toISOString(),
    durationMs,
    driver: 'evals/harness_eval.js',
    judgeModel: args.judgeModel,
    suites: [suite],
    totals: { suites: 1, checks: stats.total, passed: stats.passed, failed: stats.failed },
    allPass: !!suite.pass,
  };

  if (args.save) {
    fs.mkdirSync(args.runsDir, { recursive: true });
    let runDir = path.join(args.runsDir, stamp());
    for (let n = 2; fs.existsSync(runDir); n++) runDir = path.join(args.runsDir, `${stamp()}-${n}`);
    fs.mkdirSync(runDir, { recursive: true });
    fs.writeFileSync(path.join(runDir, 'summary.json'), JSON.stringify(scorecard, null, 2));
    const metrics = {};
    if (suite.metrics) metrics[suite.suite] = suite.metrics;
    fs.writeFileSync(path.join(runDir, 'metrics.json'), JSON.stringify(metrics, null, 2));
    console.error(`[harness_eval] artifacts: ${runDir}`);
  }

  // Console report
  console.log(`\n${suite.pass ? '[PASS]' : '[FAIL]'} ${suite.suite} (accuracy) — ${stats.passed}/${stats.total}`);
  for (const c of suite.checks || []) {
    const lat = c.latencyMs !== undefined ? ` ${Math.round(c.latencyMs)}ms` : '';
    console.log(`  ${c.pass ? 'PASS' : 'FAIL'} ${c.id}${lat}`);
    if (!c.pass) console.log(`       ${String(c.message || '').slice(0, 300)}`);
  }
  if (suite.metrics) {
    const m = suite.metrics;
    console.log(`  accuracy=${m.accuracy} total=${m.total} tp=${m.tp} fp=${m.fp} fn=${m.fn} tn=${m.tn} avgLatencyMs=${m.latencyMs}`);
    if (m.judgeProvenance) console.log(`  judgeProvenance=${JSON.stringify(m.judgeProvenance)}`);
  }
  if (args.json) console.log(JSON.stringify(scorecard, null, 2));
  process.exitCode = suite.pass ? 0 : 1;
}

main().catch(e => { console.error(`harness_eval fatal: ${e.stack || e.message}`); process.exitCode = 2; });
