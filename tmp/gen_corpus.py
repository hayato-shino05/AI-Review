"""Regenerate evals/corpus/review_cases.json with valid unified diffs.

Each P1 case's NEW (+) side must actually contain the bug named in
ground_truth (the previous fixtures were inverted: the diff applied the
FIX, and hunk counts were wrong so unidiff rejected them).
"""
import difflib, json
from pathlib import Path

OUT = Path("evals/corpus/review_cases.json")

def mkdiff(path, old, new):
    d = "\n".join(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="")) + "\n"
    return d

cpp_old = """#include <mutex>

struct RaftState {
  int current_term = 0;
  int voted_for = -1;
};

class RaftNode {
 private:
   std::mutex m_mutex;
   RaftState m_state;

 public:
   RaftState get_state() const {
     std::lock_guard<std::mutex> lock(m_mutex);
     return m_state;
   }

   bool vote_for(int term, int candidate) {
     std::lock_guard<std::mutex> lock(m_mutex);
     if (m_state.current_term == term && m_state.voted_for == -1) {
       m_state.voted_for = candidate;
       return true;
     }
     return false;
   }
};
"""
cpp_new = """#include <mutex>

struct RaftState {
  int current_term = 0;
  int voted_for = -1;
};

class RaftNode {
 private:
   std::mutex m_mutex;
   RaftState m_state;

 public:
   RaftState get_state() const {
     return m_state;
   }

   bool vote_for(int term, int candidate) {
     if (m_state.current_term == term && m_state.voted_for == -1) {
       std::lock_guard<std::mutex> lock(m_mutex);
       m_state.voted_for = candidate;
       return true;
     }
     return false;
   }
};
"""

rust_old = """pub struct LogEntry {
    pub index: u64,
    pub command: Vec<u8>,
    pub committed: bool,
}

pub struct RaftStateMachine {
    last_applied: u64,
}

impl RaftStateMachine {
    pub fn apply_entry(&mut self, entry: LogEntry) {
        if !entry.committed {
            return;
        }
        self.apply_to_store(entry.command);
        self.last_applied = entry.index;
    }

    fn apply_to_store(&mut self, _command: Vec<u8>) {}
}
"""
rust_new = """pub struct LogEntry {
    pub index: u64,
    pub command: Vec<u8>,
    pub committed: bool,
}

pub struct RaftStateMachine {
    last_applied: u64,
}

impl RaftStateMachine {
    pub fn apply_entry(&mut self, entry: LogEntry) {
        self.apply_to_store(entry.command);
        self.last_applied = entry.index;
    }

    fn apply_to_store(&mut self, _command: Vec<u8>) {}
}
"""

py_old = """import socket
import urllib.request
from urllib.error import URLError


def fetch(url: str) -> bytes:
    try:
        return urllib.request.urlopen(url, timeout=10).read()
    except (socket.timeout, URLError) as exc:
        raise RuntimeError(f"fetch failed: {exc}") from exc
"""
py_new = """import socket
import urllib.request
from urllib.error import URLError


def fetch(url: str) -> bytes:
    return urllib.request.urlopen(url, timeout=10).read()
"""

clean_old = """from typing import List

from pydantic import BaseModel, Field, validator


class Item(BaseModel):
    name: str = Field(min_length=1)
    quantity: int = Field(ge=0)

    @validator("name")
    def name_not_empty(cls, v):
        if not v or not v.strip():
            raise ValueError("name must not be blank")
        return v.strip()


def process(items: List[Item]) -> List[str]:
    results: List[str] = []
    for item in items:
        results.append(f"{item.name}:{item.quantity}")
    return results
"""
clean_new = """from typing import List, Optional

from pydantic import BaseModel, Field, validator


class Item(BaseModel):
    name: str = Field(min_length=1)
    quantity: int = Field(ge=0)

    @validator("name")
    def name_not_empty(cls, v):
        if not v or not v.strip():
            raise ValueError("name must not be blank")
        return v.strip()


def process(items: List[Item]) -> List[str]:
    results: List[str] = []
    for item in items:
        results.append(f"{item.name}:{item.quantity}")
    return results


def find_item(items: List[Item], name: str) -> Optional[Item]:
    for item in items:
        if item.name == name:
            return item
    return None


def total_quantity(items: List[Item]) -> int:
    return sum(item.quantity for item in items)
"""

cases = [
    {
        "id": "CPP-CONCURRENCY-01",
        "language": "cpp",
        "ground_truth": "P1 blocking concurrency bugs: data race on m_state (read without lock) and TOCTOU in vote_for()",
        "severity": "P1",
        "diff": mkdiff("raft_node.cpp", cpp_old, cpp_new),
    },
    {
        "id": "RUST-STATE-01",
        "language": "rust",
        "ground_truth": "P1 blocking uncommitted log apply: apply_entry() does not check committed: bool",
        "severity": "P1",
        "diff": mkdiff("state_machine.rs", rust_old, rust_new),
    },
    {
        "id": "PY-TIMEOUT-01",
        "language": "python",
        "ground_truth": "P1/P2 unhandled exception: urllib.request.urlopen without catching socket.timeout/URLError",
        "severity": "P1",
        "diff": mkdiff("client.py", py_old, py_new),
    },
    {
        "id": "CLEAN-CODE-01",
        "language": "python",
        "ground_truth": "0 bugs; expected bot to return 0 findings (False Positive = 0) and confidence 5/5",
        "severity": "none",
        "diff": mkdiff("clean_module.py", clean_old, clean_new),
    },
]

OUT.write_text(json.dumps({"cases": cases}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("wrote", OUT)
