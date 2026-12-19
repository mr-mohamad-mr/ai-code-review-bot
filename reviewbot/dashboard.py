"""Read-only dashboard: aggregate statistics + server-rendered HTML (no build step, no CDN)."""
from __future__ import annotations

import hmac
from datetime import UTC, datetime
from html import escape
from typing import Any

from .models import Severity

SEVERITIES = [s.value for s in sorted(Severity, key=lambda s: -s.rank)]
_COLORS = {"critical": "#c62828", "major": "#ef6c00", "minor": "#f9a825", "info": "#546e7a"}


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def compute_stats(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate review records (as returned by Store.list) into dashboard numbers."""
    by_status: dict[str, int] = {}
    by_sev = {s: 0 for s in SEVERITIES}
    by_repo: dict[str, dict[str, Any]] = {}
    by_day: dict[str, int] = {}
    by_cat: dict[str, int] = {}
    providers: dict[str, dict[str, Any]] = {}
    pub = {"posted": 0, "duplicates": 0, "resolved": 0, "errors": 0, "unanchored": 0}
    total_findings = 0
    for r in reviews:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
        by_day[_day(r["created_at"])] = by_day.get(_day(r["created_at"]), 0) + 1
        repo = by_repo.setdefault(r["repo"], {"reviews": 0, "findings": 0,
                                              **{s: 0 for s in SEVERITIES}})
        repo["reviews"] += 1
        for f in r["findings"]:
            sev = f.get("severity", "minor")
            by_sev[sev] = by_sev.get(sev, 0) + 1
            repo["findings"] += 1
            repo[sev] = repo.get(sev, 0) + 1
            by_cat[f.get("category", "general")] = by_cat.get(f.get("category", "general"), 0) + 1
            total_findings += 1
        name = r["provider"] or "(none)"
        p = providers.setdefault(name, {"reviews": 0, "failed": 0, "findings": 0, "_secs": 0.0, "_n": 0})
        p["reviews"] += 1
        p["findings"] += len(r["findings"])
        if r["status"] == "failed":
            p["failed"] += 1
        elif r["status"] == "done":
            p["_secs"] += max(0.0, r["updated_at"] - r["created_at"])
            p["_n"] += 1
        pb = r.get("publish") or {}
        for k in ("posted", "duplicates", "resolved"):
            pub[k] += int(pb.get(k) or 0)
        pub["errors"] += len(pb.get("errors") or []) + (1 if pb.get("error") else 0)
        pub["unanchored"] += len(pb.get("unanchored") or [])
    for p in providers.values():
        n = p.pop("_n")
        secs = p.pop("_secs")
        p["failure_rate"] = round(p["failed"] / p["reviews"], 4) if p["reviews"] else 0.0
        p["avg_seconds"] = round(secs / n, 2) if n else None
    return {"reviews": len(reviews), "findings": total_findings, "by_status": by_status,
            "by_severity": by_sev, "by_category": dict(sorted(by_cat.items())),
            "by_repo": dict(sorted(by_repo.items())), "by_day": dict(sorted(by_day.items())),
            "providers": dict(sorted(providers.items())), "publish": pub}


def filter_findings(reviews: list[dict[str, Any]], severity: str | None = None,
                    repo: str | None = None) -> list[dict[str, Any]]:
    out = []
    for r in reviews:
        if repo and r["repo"] != repo:
            continue
        for f in r["findings"]:
            if severity and f.get("severity") != severity:
                continue
            out.append({**f, "repo": r["repo"], "number": r["number"], "review_id": r["id"],
                        "head_sha": r["head_sha"],
                        "url": f"https://github.com/{r['repo']}/pull/{r['number']}"})
    return out


def check_token(expected: str | None, supplied: str | None) -> bool:
    if not expected:
        return True
    return supplied is not None and hmac.compare_digest(expected.encode(), supplied.encode())


# ---- HTML ----------------------------------------------------------------

_CSS = ("body{font:15px system-ui,sans-serif;margin:0;background:#f6f8fa;color:#1f2328}"
        "main{max-width:1000px;margin:auto;padding:16px}h1{font-size:22px}h2{font-size:17px;margin-top:28px}"
        "table{border-collapse:collapse;width:100%;background:#fff}th,td{border:1px solid #d0d7de;"
        "padding:6px 9px;text-align:left}th{background:#eaeef2}.cards{display:flex;gap:12px;flex-wrap:wrap}"
        ".card{background:#fff;border:1px solid #d0d7de;border-radius:8px;padding:10px 16px}"
        ".card b{display:block;font-size:24px}.sev{color:#fff;border-radius:4px;padding:1px 7px;font-size:12px}"
        ".bar{display:inline-block;height:10px;background:#4c78a8;vertical-align:middle}"
        "a{color:#0969da}code{background:#eaeef2;padding:1px 4px;border-radius:4px}")


def _page(title: str, body: str, token_q: str = "") -> str:
    return (f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{escape(title)}</title><style>{_CSS}</style><main>"
            f"<nav><a href='/dashboard{token_q}'>Dashboard</a></nav>{body}</main></html>")


def _sev(s: str) -> str:
    return f"<span class=sev style='background:{_COLORS.get(s, '#546e7a')}'>{escape(s)}</span>"


def _table(head: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "<p><i>No data yet.</i></p>"
    return ("<table><tr>" + "".join(f"<th>{escape(h)}</th>" for h in head) + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>")


def render_dashboard(stats: dict[str, Any], recent: list[dict[str, Any]], token_q: str = "") -> str:
    s = stats
    cards = "".join(f"<div class=card><b>{v}</b>{escape(k)}</div>" for k, v in [
        ("reviews", s["reviews"]), ("findings", s["findings"]),
        ("comments posted", s["publish"]["posted"]), ("duplicates skipped", s["publish"]["duplicates"]),
        ("resolved", s["publish"]["resolved"]), ("failed reviews", s["by_status"].get("failed", 0))])
    mx = max(s["by_day"].values(), default=1)
    sev = _table(["Severity", "Findings"], [[_sev(k), str(v)] for k, v in s["by_severity"].items()])
    repos = _table(["Repository", "Reviews", "Findings"] + [x for x in SEVERITIES],
                   [[f"<a href='/dashboard/findings{token_q}{'&' if token_q else '?'}repo={escape(n, quote=True)}'>"
                     f"{escape(n)}</a>", str(d["reviews"]), str(d["findings"])]
                    + [str(d.get(x, 0)) for x in SEVERITIES] for n, d in s["by_repo"].items()])
    prov = _table(["Provider", "Reviews", "Failed", "Failure rate", "Avg seconds", "Findings"],
                  [[escape(n), str(p["reviews"]), str(p["failed"]), f"{p['failure_rate'] * 100:.1f}%",
                    "-" if p["avg_seconds"] is None else str(p["avg_seconds"]), str(p["findings"])]
                   for n, p in s["providers"].items()])
    days = _table(["Day (UTC)", "Reviews"],
                  [[escape(d), f"{n} <span class=bar style='width:{int(200 * n / mx)}px'></span>"]
                   for d, n in s["by_day"].items()])
    rec = _table(["#", "PR", "Commit", "Status", "Provider", "Findings"],
                 [[f"<a href='/dashboard/reviews/{r['id']}{token_q}'>{r['id']}</a>",
                   f"<a href='https://github.com/{escape(r['repo'], quote=True)}/pull/{r['number']}'>"
                   f"{escape(r['repo'])}#{r['number']}</a>", f"<code>{escape(r['head_sha'][:7])}</code>",
                   escape(r["status"]), escape(r["provider"] or "-"), str(len(r["findings"]))]
                  for r in recent])
    body = (f"<h1>AI Code Review Bot</h1><div class=cards>{cards}</div><h2>Findings by severity</h2>{sev}"
            f"<h2>By repository</h2>{repos}<h2>Providers</h2>{prov}<h2>Reviews per day</h2>{days}"
            f"<h2>Recent reviews</h2>{rec}")
    return _page("AI Code Review Bot", body, token_q)


def render_review(r: dict[str, Any], token_q: str = "") -> str:
    url = f"https://github.com/{r['repo']}/pull/{r['number']}"
    rows = [[_sev(f["severity"]), f"<code>{escape(f['path'])}:{f['line']}</code>", escape(f["category"]),
             escape(f["message"])]
            for f in sorted(r["findings"], key=lambda f: (-Severity.parse(f["severity"]).rank, f["path"], f["line"]))]
    pb = r.get("publish") or {}
    body = (f"<h1>Review #{r['id']}</h1><p><a href='{escape(url, quote=True)}'>{escape(r['repo'])}#{r['number']}</a>"
            f" · <code>{escape(r['head_sha'][:7])}</code> · {escape(r['status'])}"
            f" · provider {escape(r['provider'] or '-')}</p>"
            f"<p>{escape(r['summary'])}</p>" + (f"<p><b>Reason:</b> {escape(r['reason'])}</p>" if r["reason"] else "")
            + f"<p>Posted {int(pb.get('posted') or 0)}, duplicates {int(pb.get('duplicates') or 0)}, "
              f"resolved {int(pb.get('resolved') or 0)}.</p><h2>Findings</h2>"
            + _table(["Severity", "Location", "Category", "Message"], rows))
    return _page(f"Review #{r['id']}", body, token_q)


def render_findings(items: list[dict[str, Any]], token_q: str = "") -> str:
    rows = [[_sev(f["severity"]), f"<a href='{escape(f['url'], quote=True)}'>{escape(f['repo'])}#{f['number']}</a>",
             f"<code>{escape(f['path'])}:{f['line']}</code>", escape(f["message"])] for f in items[:500]]
    return _page("Findings", "<h1>Findings</h1>" + _table(["Severity", "PR", "Location", "Message"], rows), token_q)
