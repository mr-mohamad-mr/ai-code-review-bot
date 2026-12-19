"""Offline, deterministic rule-based provider.

Runs with zero credentials and zero cost, so the bot is useful (and fully
testable) without any LLM. Rules only look at added lines.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..models import Finding, Severity
from .base import ReviewRequest


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: re.Pattern[str]
    severity: Severity
    category: str
    message: str
    exts: tuple[str, ...] = ()  # empty = all files
    fix: Callable[[str], str | None] | None = None  # line -> replacement line (suggestion)

    def suggest(self, line: str) -> str | None:
        if self.fix is None:
            return None
        new = self.fix(line)
        return new if new is not None and new != line else None

    def applies_to(self, path: str) -> bool:
        return not self.exts or path.lower().endswith(self.exts)


PY = (".py",)
JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")

RULES: tuple[Rule, ...] = (
    Rule("hardcoded-secret",
         re.compile(r"""(?i)\b(api[_-]?key|secret|passw(or)?d|token|private[_-]?key)\b\s*[:=]\s*['"][^'"\s]{8,}['"]"""),
         Severity.CRITICAL, "security",
         "Possible hard-coded secret. Load it from the environment or a secret manager."),
    Rule("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), Severity.CRITICAL, "security",
         "Looks like an AWS access key ID committed to the repo. Revoke it and use env/config."),
    Rule("private-key-block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
         Severity.CRITICAL, "security", "A private key is being committed."),
    Rule("py-eval", re.compile(r"(?<![\w.])(eval|exec)\s*\("), Severity.MAJOR, "security",
         "eval/exec on dynamic input allows code injection.", PY),
    Rule("js-eval", re.compile(r"(?<![\w.])eval\s*\(|new\s+Function\s*\("), Severity.MAJOR, "security",
         "eval/new Function allows code injection.", JS),
    Rule("py-shell-true", re.compile(r"subprocess\.\w+\(.*shell\s*=\s*True"), Severity.MAJOR, "security",
         "shell=True with interpolated input risks command injection; pass an argument list.", PY),
    Rule("py-sql-fstring",
         re.compile(r"""(?i)\.execute\(\s*f['"].*\b(select|insert|update|delete)\b"""
                    r"""|\.execute\(\s*['"].*\b(select|insert|update|delete)\b.*['"]\s*(%|\.format\()"""),
         Severity.MAJOR, "security",
         "SQL built with string formatting is injectable; use parameterised queries.", PY),
    Rule("py-yaml-load", re.compile(r"yaml\.load\((?![^)]*Loader\s*=\s*yaml\.SafeLoader)"),
         Severity.MAJOR, "security", "yaml.load without SafeLoader can execute arbitrary code; use yaml.safe_load.", PY,
         fix=lambda ln: re.sub(r"yaml\.load\(([^,()]*)\)", r"yaml.safe_load(\1)", ln)),
    Rule("py-pickle-load", re.compile(r"pickle\.loads?\("), Severity.MINOR, "security",
         "Unpickling untrusted data executes code. Make sure the source is trusted.", PY),
    Rule("verify-false", re.compile(r"verify\s*=\s*False"), Severity.MAJOR, "security",
         "TLS certificate verification is disabled.", PY,
         fix=lambda ln: re.sub(r"verify\s*=\s*False", "verify=True", ln)),
    Rule("py-bare-except", re.compile(r"^\s*except\s*:\s*(#.*)?$"), Severity.MINOR, "error-handling",
         "Bare except also swallows KeyboardInterrupt/SystemExit; catch specific exceptions.", PY,
         fix=lambda ln: re.sub(r"except\s*:", "except Exception:", ln, count=1)),
    Rule("py-mutable-default", re.compile(r"def \w+\(.*=\s*(\[\]|\{\}|set\(\))\s*[,)]"),
         Severity.MINOR, "bug", "Mutable default argument is shared across calls; default to None.", PY),
    Rule("py-print-debug", re.compile(r"^\s*(print\(|breakpoint\(\)|import pdb|pdb\.set_trace\(\))"),
         Severity.INFO, "maintainability", "Debug output/breakpoint left in code; use logging or remove.", PY),
    Rule("js-console-log", re.compile(r"\bconsole\.(log|debug)\("), Severity.INFO, "maintainability",
         "console.log left in code.", JS),
    Rule("js-loose-equality", re.compile(r"[^=!<>]==[^=]|!=[^=]"), Severity.INFO, "bug",
         "Loose equality coerces types; prefer === / !==.", JS),
    Rule("todo-comment", re.compile(r"(#|//|/\*)\s*(TODO|FIXME|XXX|HACK)\b"), Severity.INFO,
         "maintainability", "New TODO/FIXME added; consider tracking it in an issue."),
)


class HeuristicProvider:
    name = "heuristic"

    def __init__(self, rules: tuple[Rule, ...] = RULES):
        self.rules = rules

    async def review(self, request: ReviewRequest) -> list[Finding]:
        disabled = set(request.disabled_rules)
        active = [r for r in self.rules if r.id not in disabled]
        findings: list[Finding] = []
        for fd in request.files:
            for line_no, text in sorted(fd.added_lines.items()):
                for rule in active:
                    if rule.applies_to(fd.path) and rule.pattern.search(text):
                        findings.append(Finding(path=fd.path, line=line_no, severity=rule.severity,
                                                category=rule.category,
                                                message=f"[{rule.id}] {rule.message}",
                                                suggestion=rule.suggest(text),
                                                source=self.name))
        return findings
