import json

import httpx
import pytest

from reviewbot.diff import parse_patch
from reviewbot.llm import (HeuristicProvider, OpenAICompatProvider, ProviderError, ProviderRegistry,
                           ReviewRequest, build_messages, default_registry, parse_findings)
from reviewbot.models import PullRequestRef, Severity

PR = PullRequestRef(owner="o", repo="r", number=1, head_sha="s", title="T", body="B")


def req(patch, path="m.py", **kw):
    return ReviewRequest(pr=PR, files=[parse_patch(patch, path)], **kw)


def added(lines):
    return "@@ -0,0 +1,%d @@\n" % len(lines) + "\n".join("+" + l for l in lines)


async def rule_ids(lines, path="m.py", **kw):
    fs = await HeuristicProvider().review(req(added(lines), path, **kw))
    return [(f.line, f.message.split("]")[0][1:]) for f in fs]


@pytest.mark.parametrize("line,rule", [
    ('password = "hunter2hunter2"', "hardcoded-secret"),
    ("key = 'AKIAABCDEFGHIJKLMNOP'", "aws-access-key"),
    ("x = eval(user_input)", "py-eval"),
    ("subprocess.run(cmd, shell=True)", "py-shell-true"),
    ("cur.execute(f\"SELECT * FROM t WHERE id={i}\")", "py-sql-fstring"),
    ("data = yaml.load(fh)", "py-yaml-load"),
    ("requests.get(u, verify=False)", "verify-false"),
    ("except:", "py-bare-except"),
    ("def f(a, b=[]):", "py-mutable-default"),
    ("print('debug')", "py-print-debug"),
    ("# TODO: fix", "todo-comment"),
])
async def test_python_rules_fire(line, rule):
    assert (1, rule) in await rule_ids([line])


@pytest.mark.parametrize("line", [
    "data = yaml.safe_load(fh)",
    "cur.execute('SELECT * FROM t WHERE id=?', (i,))",
    "model.eval()",
    "password = os.environ['PW']",
])
async def test_python_rules_quiet_on_safe_code(line):
    assert await rule_ids([line]) == []


async def test_js_rules_scoped_by_extension():
    assert (1, "js-console-log") in await rule_ids(["console.log(x)"], path="a.ts")
    assert await rule_ids(["console.log(x)"], path="a.py") == []


async def test_disabled_rules_respected():
    assert await rule_ids(["# TODO x"], disabled_rules=["todo-comment"]) == []


async def test_only_added_lines_checked():
    fs = await HeuristicProvider().review(req("@@ -1,2 +1,2 @@\n print('ctx')\n-a\n+b", "m.py"))
    assert fs == []


def test_build_messages_includes_context():
    msgs = build_messages(req(added(["x = 1"]), instructions="Use FastAPI idioms"))
    assert msgs[0]["role"] == "system" and "JSON" in msgs[0]["content"]
    user = msgs[1]["content"]
    assert "o/r#1" in user and "Use FastAPI idioms" in user and "    1|+x = 1" in user and "B" in user


@pytest.mark.parametrize("text", [
    '{"findings": [{"path": "a.py", "line": 3, "severity": "high", "message": "boom"}]}',
    '```json\n{"findings": [{"path": "a.py", "line": 3, "severity": "critical", "message": "boom"}]}\n```',
    'Sure! Here you go: [{"path": "a.py", "line": 3, "severity": "critical", "message": "boom"}] hope it helps',
])
def test_parse_findings_tolerant(text):
    fs, bad = parse_findings(text, "x")
    assert bad == 0 and len(fs) == 1
    assert fs[0].severity is Severity.CRITICAL and fs[0].source == "x"


def test_parse_findings_counts_invalid_items():
    fs, bad = parse_findings(json.dumps({"findings": [
        {"path": "a.py", "line": 0, "message": "bad line"},
        {"path": "a.py", "line": 2, "message": ""},
        "nope",
        {"path": "a.py", "line": 2, "severity": "weird", "message": "bad sev"},
        {"path": "a.py", "line": 2, "message": "ok"}]}), "x")
    assert len(fs) == 1 and bad == 4


@pytest.mark.parametrize("text", ["not json at all", '{"findings": 3}', "42"])
def test_parse_findings_rejects(text):
    with pytest.raises(ProviderError):
        parse_findings(text, "x")


async def test_openai_provider_request_and_parse():
    seen = {}

    def handler(r: httpx.Request):
        seen["auth"] = r.headers.get("authorization")
        seen["body"] = json.loads(r.content)
        content = json.dumps({"findings": [{"path": "m.py", "line": 1, "severity": "major",
                                            "category": "bug", "message": "off by one"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    p = OpenAICompatProvider(api_key="k", base_url="http://llm.local/v1/", model="m1",
                             transport=httpx.MockTransport(handler))
    fs = await p.review(req(added(["x = 1"]), model="override"))
    assert seen["auth"] == "Bearer k"
    assert seen["body"]["model"] == "override" and seen["body"]["temperature"] == 0
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert fs[0].message == "off by one" and fs[0].source == "openai"
    await p.aclose()


@pytest.mark.parametrize("resp", [
    httpx.Response(500, text="boom"),
    httpx.Response(200, json={"nope": 1}),
    httpx.Response(200, json={"choices": [{"message": {"content": "no json"}}]}),
])
async def test_openai_provider_errors(resp):
    p = OpenAICompatProvider(api_key=None, transport=httpx.MockTransport(lambda r: resp))
    with pytest.raises(ProviderError):
        await p.review(req(added(["x"])))
    await p.aclose()


async def test_openai_network_error():
    def handler(r):
        raise httpx.ConnectError("down")
    p = OpenAICompatProvider(api_key=None, transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError):
        await p.review(req(added(["x"])))
    await p.aclose()


def test_registry():
    reg = default_registry()
    assert reg.names() == ["heuristic"]
    assert reg.get("heuristic") is reg.get("heuristic")
    with pytest.raises(KeyError):
        reg.get("nope")
    reg.register("custom", HeuristicProvider)
    assert "custom" in reg.names()


@pytest.mark.parametrize("line,suggestion", [
    ("    except:", "    except Exception:"),
    ("data = yaml.load(fh)", "data = yaml.safe_load(fh)"),
    ("r = requests.get(u, verify = False)", "r = requests.get(u, verify=True)"),
    ("x = eval(user_input)", None),  # no safe mechanical fix -> no suggestion
])
async def test_heuristic_suggestions(line, suggestion):
    [f] = await HeuristicProvider().review(req(added([line])))
    assert f.suggestion == suggestion


@pytest.mark.parametrize("line,rule", [
    ("-----BEGIN RSA PRIVATE KEY-----", "private-key-block"),
    ("const x = eval(input)", "js-eval"),
    ("const f = new Function('a', body)", "js-eval"),
    ("obj = pickle.loads(blob)", "py-pickle-load"),
    ("if (a == b) {", "js-loose-equality"),
])
async def test_more_rules_fire(line, rule):
    path = "a.ts" if rule.startswith("js") else "m.py"
    assert (1, rule) in await rule_ids([line], path=path)


async def test_yaml_load_with_safe_loader_is_quiet():
    assert await rule_ids(["d = yaml.load(fh, Loader=yaml.SafeLoader)"]) == []
