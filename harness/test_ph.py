import hashlib
import http.server
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import threading
from typing import ClassVar

import pytest

HERE = pathlib.Path(__file__).parent
_loader = importlib.machinery.SourceFileLoader("ph", str(HERE / "ph"))
_spec = importlib.util.spec_from_loader("ph", _loader)
ph = importlib.util.module_from_spec(_spec)
_loader.exec_module(ph)

# Stands in for `ssh ph@gpu-box`: plays run-job's `run` and `fetch` against a local directory.
FAKE_SSH = """#!/usr/bin/env python3
import os, shlex, subprocess, sys
args = shlex.split(sys.argv[-1])
d = os.path.join(os.environ["FAKE_REMOTE"], args[1], args[2])
if args[0] == "run":
    os.makedirs(d, exist_ok=True)
    subprocess.run(["tar", "-C", d, "-xf", "-"], stdin=sys.stdin, check=True)
    sys.exit(subprocess.call(["bash", "-c", shlex.join(args[args.index("--") + 1:])], cwd=d))
os.makedirs(os.path.join(d, "out"), exist_ok=True)
sys.exit(subprocess.call(["tar", "-C", os.path.join(d, "out"), "-cf", "-", "."]))
"""


def _events(tmp_path):
    return [json.loads(x) for x in (tmp_path / "events.jsonl").read_text().splitlines()]


def _jobs(tmp_path):
    return [json.loads(x) for x in (tmp_path / "jobs.jsonl").read_text().splitlines()]


def test_event_appends_one_valid_line(tmp_path, monkeypatch):
    monkeypatch.setenv("PH_WORK", str(tmp_path))
    ph.main(["event", "metric", "exact match", "--experiment_id", "E1", "--name", "exact_match", "--value", "0.86"])
    line = json.loads((tmp_path / "events.jsonl").read_text().splitlines()[-1])
    assert line["type"] == "metric" and line["value"] == 0.86 and line["experiment_id"] == "E1"


def test_remaining_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("PH_WORK", str(tmp_path))
    monkeypatch.setenv("PH_GPU_BUDGET_S", "570")
    (tmp_path / ".gpu_used").write_text("500.5")
    assert ph.remaining_budget() == 69


def test_gpu_refuses_when_budget_spent(tmp_path, monkeypatch):
    monkeypatch.setenv("PH_WORK", str(tmp_path))
    monkeypatch.setenv("PH_GPU_BUDGET_S", "570")
    (tmp_path / ".gpu_used").write_text("570")
    assert ph.main(["gpu", "E1", "--", "true"]) == 3
    assert json.loads((tmp_path / "events.jsonl").read_text().splitlines()[-1])["type"] == "error"


def test_filter_agent_keeps_text_and_truncated_tool_calls():
    lines = [
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Planning E1"}]}}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "x" * 900}}]}}),
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "huge"}]}}),
        json.dumps({"type": "result", "total_cost_usd": 0.42, "num_turns": 12}),
    ]
    out = [json.loads(o) for o in ph.filter_lines(lines)]
    assert [o["type"] for o in out] == ["text", "tool", "result"]
    assert len(out[1]["message"]) <= 520 and out[2]["cost_usd"] == 0.42


def _base(tmp_path, monkeypatch):
    monkeypatch.setenv("PH_WORK", str(tmp_path))
    (tmp_path / "sources.json").write_text(json.dumps([
        {"id": "S2", "title": "LoRA", "url": "u", "quote": "q", "read_depth": "full"},
        {"id": "S7", "title": "Abstract only", "url": "v", "quote": "r", "read_depth": "abstract"},
    ]))
    (tmp_path / "plan.json").write_text(json.dumps({
        "hypotheses": [{"id": "H1", "text": "x"}],
        "experiments": [{"id": "E1", "hypothesis_id": "H1", "measures": "exact_match"},
                        {"id": "E2", "hypothesis_id": "H1", "measures": "exact_match"}],
    }))


def _job(tmp_path, exp="E1", out_name="score.json", payload='{"exact": 0.862}'):
    exp_dir = tmp_path / "exp" / exp
    (exp_dir / "out").mkdir(parents=True, exist_ok=True)
    (exp_dir / "make.sh").write_text(f"echo '{payload}' > out/{out_name}\n")
    assert ph.main(["run", exp, "--", "bash", "make.sh"]) == 0


def test_gpu_runs_remotely_records_the_job_and_fetches_out(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    bin_dir, remote = tmp_path / "bin", tmp_path / "remote"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(FAKE_SSH)
    (bin_dir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    for k, v in {"PH_GPU_HOST": "ph@gpu", "PH_GPU_KEY": "/dev/null", "PH_RUN_ID": "run-abc", "PH_GPU_BUDGET_S": "600"}.items():
        monkeypatch.setenv(k, v)
    exp_dir = tmp_path / "exp" / "E1"
    exp_dir.mkdir(parents=True)
    (exp_dir / "train.sh").write_text("mkdir -p out && echo '{\"exact\": 0.9}' > out/score.json && echo trained\n")

    assert ph.main(["gpu", "E1", "--", "bash", "train.sh"]) == 0

    job = _jobs(tmp_path)[-1]
    assert (job["job_id"], job["kind"], job["exit_code"]) == ("J1", "gpu", 0)
    assert [i["path"] for i in job["inputs"]] == ["train.sh"]
    assert [o["path"] for o in job["outputs"]] == ["out/score.json"]
    assert job["log_path"] == "exp/E1/gpu-J1.log" and "trained" in (exp_dir / "gpu-J1.log").read_text()
    assert (exp_dir / "out" / "score.json").exists() and float((tmp_path / ".gpu_used").read_text()) > 0
    assert ph.main(["metric", "E1", "exact_match", "0.9", "--from", "out/score.json"]) == 0
    assert _events(tmp_path)[-1]["job_id"] == "J1"


def test_run_records_a_job_with_hashed_inputs_and_outputs(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    _job(tmp_path)
    job = json.loads((tmp_path / "jobs.jsonl").read_text().splitlines()[-1])
    assert job["job_id"] == "J1" and job["exit_code"] == 0 and job["kind"] == "cpu"
    assert [i["path"] for i in job["inputs"]] == ["make.sh"] and job["inputs"][0]["sha256"]
    assert [o["path"] for o in job["outputs"]] == ["out/score.json"]


def test_metric_requires_an_artifact_a_job_produced(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    _job(tmp_path)
    (tmp_path / "exp" / "E1" / "out" / "forged.json").write_text("{}")
    assert ph.main(["metric", "E1", "exact_match", "0.862", "--from", "out/forged.json"]) == 1
    assert ph.main(["metric", "E1", "exact_match", "0.862", "--from", "out/score.json", "--baseline", "0.412"]) == 0
    m = json.loads((tmp_path / "events.jsonl").read_text().splitlines()[-1])
    assert (m["id"], m["job_id"], m["baseline"]) == ("E1:exact_match", "J1", 0.412)


def _results(value=0.862, cite="[E1:exact_match]"):
    return {"experiments": [{"id": "E1", "status": "done", "gpu_seconds": 0,
                             "metrics": [{"id": "E1:exact_match", "name": "exact_match", "value": value, "baseline": 0.412}]}],
            "hypotheses": [{"id": "H1", "verdict": "supported", "evidence": f"Rose to 0.862 {cite}, as [S2] found."}],
            "next_directions": ["more seeds"]}


def _measured(tmp_path, monkeypatch, results=None, report="# Result\n\nExact match reached 0.862 [E1:exact_match].\n"):
    _base(tmp_path, monkeypatch)
    _job(tmp_path)
    ph.main(["metric", "E1", "exact_match", "0.862", "--from", "out/score.json", "--baseline", "0.412"])
    (tmp_path / "results.json").write_text(json.dumps(results or _results()))
    (tmp_path / "report.md").write_text(report)


def test_finish_passes_a_cited_consistent_result(tmp_path, monkeypatch):
    _measured(tmp_path, monkeypatch)
    assert ph.check_results(tmp_path) == []
    assert ph.main(["finish"]) == 0
    assert _events(tmp_path)[-1]["type"] == "finished"


def test_finish_lists_every_problem(tmp_path, monkeypatch):
    _measured(tmp_path, monkeypatch, results=_results(value=0.9, cite="[E9:made_up]"),
              report="Accuracy went up 12.5% overall.\n\nSee [S8].\n")
    problems = "\n".join(ph.check_results(tmp_path))
    for needle in ("[S8]", "[E9:made_up]", "0.9", "paragraph 1"):
        assert needle in problems
    assert ph.main(["finish"]) == 1


def test_finish_reports_a_malformed_results_file(tmp_path, monkeypatch):
    bad = _results()
    bad["hypotheses"][0]["verdict"] = "probably"
    _measured(tmp_path, monkeypatch, results=bad)
    assert any("verdict" in p for p in ph.check_results(tmp_path))


def test_numbers_inside_names_need_no_citation(tmp_path, monkeypatch):
    _measured(tmp_path, monkeypatch, report="We tuned Qwen3-0.6B with halo 1.3.0.\n\n```\nlearning_rate: 0.0002\n```\n")
    assert ph.check_results(tmp_path) == []


def test_sources_lists_read_depth(tmp_path, monkeypatch, capsys):
    _base(tmp_path, monkeypatch)
    assert ph.main(["sources"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any("S2" in x and "full" in x for x in lines) and any("S7" in x and "abstract" in x for x in lines)


def test_propose_allows_one_unplanned_experiment(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    assert ph.main(["run", "E9", "--", "true"]) == 3
    assert ph.main(["propose", "E1", "already planned"]) == 3
    assert ph.main(["propose", "E3", "r=16 sits between the two ranks"]) == 0
    assert ph.main(["propose", "E4", "one more"]) == 3
    deviation = [e for e in _events(tmp_path) if e["type"] == "deviation"]
    assert len(deviation) == 1 and deviation[0]["experiment_id"] == "E3"
    assert ph.main(["run", "E3", "--", "true"]) == 0


def test_cpu_job_times_out(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    monkeypatch.setattr(ph, "CPU_TIMEOUT_S", 1)
    (tmp_path / "exp" / "E1").mkdir(parents=True)
    assert ph.main(["run", "E1", "--", "sleep", "5"]) == 124
    assert _jobs(tmp_path)[-1]["exit_code"] == 124


def test_at_most_three_jobs_per_experiment(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    for _ in range(3):
        _job(tmp_path)
    assert ph.main(["run", "E1", "--", "bash", "make.sh"]) == 3
    assert len(_jobs(tmp_path)) == 3


def test_identical_failing_command_is_refused_after_two_failures(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    exp_dir = tmp_path / "exp" / "E1"
    exp_dir.mkdir(parents=True)
    (exp_dir / "go.sh").write_text("exit 1\n")
    assert ph.main(["run", "E1", "--", "bash", "go.sh"]) == 1
    assert ph.main(["run", "E1", "--", "bash", "go.sh"]) == 1
    assert ph.main(["run", "E1", "--", "bash", "go.sh"]) == 3
    (exp_dir / "go.sh").write_text("exit 0\n")
    assert ph.main(["run", "E1", "--", "bash", "go.sh"]) == 0


def test_finish_requires_cited_papers_to_be_opened(tmp_path, monkeypatch):
    _measured(tmp_path, monkeypatch, report="Exact match reached 0.862 [E1:exact_match], as in [S2].\n")
    assert any("[S2]" in p and "opened" in p for p in ph.check_results(tmp_path))
    read = {"type": "tool", "name": "Read", "message": json.dumps({"file_path": "/work/papers/S2.md"})}
    (tmp_path / "agent.jsonl").write_text(json.dumps(read) + "\n")
    assert ph.check_results(tmp_path) == []
    bash = {"type": "tool", "name": "Bash", "message": json.dumps({"command": "ph sources S2"})}
    (tmp_path / "agent.jsonl").write_text(json.dumps(bash) + "\n")
    assert ph.check_results(tmp_path) == []


def test_finish_checks_quotes_against_the_paper(tmp_path, monkeypatch):
    opened = json.dumps({"type": "tool", "name": "Read", "message": '{"file_path": "/work/papers/S2.md"}'})
    _measured(tmp_path, monkeypatch, report='LoRA "matches full fine-tuning" [S2] and we saw 0.862 [E1:exact_match].\n')
    (tmp_path / "agent.jsonl").write_text(opened + "\n")
    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "S2.md").write_text("# Results\n\nLoRA matches   full\nfine-tuning on most tasks.\n")
    assert ph.check_results(tmp_path) == []
    (tmp_path / "report.md").write_text('LoRA "beats full fine-tuning" [S2], and 0.862 [E1:exact_match].\n')
    assert any("beats full fine-tuning" in p for p in ph.check_results(tmp_path))


def test_finish_requires_the_planned_metric_per_hypothesis(tmp_path, monkeypatch):
    plan = {"hypotheses": [{"id": "H1", "text": "x"}, {"id": "H2", "text": "y"}],
            "experiments": [{"id": "E1", "hypothesis_id": "H1", "measures": "exact_match"},
                            {"id": "E2", "hypothesis_id": "H2", "measures": "exact_match"}]}
    results = _results()
    results["hypotheses"].append({"id": "H2", "verdict": "refuted", "evidence": "No gain [E1:exact_match]."})
    _measured(tmp_path, monkeypatch, results=results)
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    problems = ph.check_results(tmp_path)
    assert any("H2" in p and "E2" in p for p in problems) and not any("H1" in p for p in problems)


def test_finish_requires_the_metric_the_plan_names(tmp_path, monkeypatch):
    results = _results(cite="[E1:lenient_match]")
    _measured(tmp_path, monkeypatch, results=results)
    ph.main(["metric", "E1", "lenient_match", "0.87", "--from", "out/score.json"])
    assert any("H1" in p and "[E1:exact_match]" in p for p in ph.check_results(tmp_path))


def test_check_9_accepts_a_per_rank_metric_of_the_planned_measure(tmp_path, monkeypatch):
    _measured(tmp_path, monkeypatch, results=_results(cite="[E1:exact_match_r16]"))
    ph.main(["metric", "E1", "exact_match_r16", "0.9", "--from", "out/score.json"])
    ph.main(["metric", "E1", "exact_matches", "0.9", "--from", "out/score.json"])
    assert not any("H1" in p for p in ph.check_results(tmp_path))
    (tmp_path / "results.json").write_text(json.dumps(_results(cite="[E1:exact_matches]")))
    assert any("H1" in p for p in ph.check_results(tmp_path))


def test_check_9_accepts_a_per_config_simulation_metric(tmp_path, monkeypatch):
    # sim.sh writes out/<config>.json, and BRIEF names its metrics <measures>_<config>.
    _measured(tmp_path, monkeypatch, results=_results(cite="[E1:seconds_balanced_angle_only]"))
    plan = json.loads((tmp_path / "plan.json").read_text())
    plan["experiments"][0]["measures"] = "seconds_balanced"
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    ph.main(["metric", "E1", "seconds_balanced_angle_only", "9.67", "--from", "out/score.json"])
    assert not any("H1" in p for p in ph.check_results(tmp_path))


class _WebStub(http.server.BaseHTTPRequestHandler):
    """Plays the API's /api/runs/<run>/web/<kind> endpoints; replies are set per test by kind."""

    replies: ClassVar[dict] = {}
    seen: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _WebStub.seen.append((self.path, self.headers.get("Authorization"), body))
        status, payload, *short = _WebStub.replies[self.path.rsplit("/", 1)[-1]]
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        # A third element announces that many more bytes than are sent: a body cut off mid-way.
        self.send_header("Content-Length", str(len(data) + (short[0] if short else 0)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def web(tmp_path, monkeypatch):
    _base(tmp_path, monkeypatch)
    _WebStub.replies, _WebStub.seen = {}, []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _WebStub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for proxy in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        monkeypatch.delenv(proxy, raising=False)
    monkeypatch.setenv("PH_API_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("PH_RUN_ID", "run-x")
    monkeypatch.setenv("PH_RUN_TOKEN", "tok")
    yield _WebStub
    server.shutdown()


SEARCH_REPLY = {"as_of": "2025-06-01T00:00:00Z", "results": [
    {"title": "LoRA ranks", "url": "https://example.org/lora", "snippet": "s",
     "published_at": "2024-02-01T00:00:00Z", "acquired_at": "2024-02-03T00:00:00Z"}]}
FETCH_REPLY = {"url": "https://example.org/lora", "status": "ok", "title": "LoRA ranks",
               "acquired_at": "2024-02-03T00:00:00Z", "published_at": None, "content": "Rank 8 is enough.",
               "truncated": False, "total_chars": 17}


def test_web_search_writes_the_response_and_records_a_job(web, tmp_path, capsys):
    web.replies["search"] = (200, SEARCH_REPLY)
    assert ph.main(["web", "search", "lora rank", "--as-of", "2025-06-01", "--n", "3"]) == 0

    path, auth, body = web.seen[-1]
    assert (path, auth) == ("/api/runs/run-x/web/search", "Bearer tok")
    assert body == {"query": "lora rank", "as_of": "2025-06-01T00:00:00Z", "max_results": 3}
    written = tmp_path / "web" / "W1.json"
    assert json.loads(written.read_text()) == SEARCH_REPLY
    job = _jobs(tmp_path)[-1]
    assert (job["kind"], job["exit_code"], job["gpu_seconds"], job["inputs"]) == ("web", 0, 0, [])
    assert job["command"] == "ph web search 'lora rank' --as-of 2025-06-01 --n 3"
    assert job["outputs"] == [{"path": "web/W1.json", "bytes": written.stat().st_size,
                               "sha256": hashlib.sha256(written.read_bytes()).hexdigest()}]
    out = capsys.readouterr().out
    assert "LoRA ranks" in out and "https://example.org/lora" in out and "2024-02-03" in out


def test_web_fetch_writes_the_page_text(web, tmp_path, capsys):
    web.replies["fetch"] = (200, FETCH_REPLY)
    web.replies["search"] = (200, SEARCH_REPLY)
    assert ph.main(["web", "search", "lora"]) == 0
    assert ph.main(["web", "fetch", "https://example.org/lora", "--as-of", "2025-06-01T12:00:00Z"]) == 0

    assert web.seen[-1][2] == {"url": "https://example.org/lora", "as_of": "2025-06-01T12:00:00Z"}
    assert web.seen[0][2]["as_of"] is None and web.seen[0][2]["max_results"] == 8
    assert (tmp_path / "web" / "W2.md").read_text() == "Rank 8 is enough."
    assert _jobs(tmp_path)[-1]["outputs"][0]["path"] == "web/W2.md"
    out = capsys.readouterr().out
    assert "W2.md" in out and "17 chars" in out and "2024-02-03" in out and "ok" in out


@pytest.mark.parametrize("status", [401, 429])
def test_web_refusal_prints_the_detail_and_records_a_failed_job(web, tmp_path, capsys, status):
    web.replies["search"] = (status, {"detail": "the run has made 30 web calls"})
    assert ph.main(["web", "search", "lora"]) == 3
    assert "the run has made 30 web calls" in capsys.readouterr().err
    job = _jobs(tmp_path)[-1]
    assert (job["kind"], job["exit_code"], job["outputs"]) == ("web", 1, [])


def test_web_rejects_a_malformed_date_before_calling(web):
    assert ph.main(["web", "search", "lora", "--as-of", "June 2025"]) == 2
    assert web.seen == []


def test_finish_still_passes_with_web_jobs(web, tmp_path, monkeypatch):
    web.replies["search"] = (200, SEARCH_REPLY)
    assert ph.main(["web", "search", "lora"]) == 0
    _measured(tmp_path, monkeypatch)
    assert ph.check_results(tmp_path) == []


def test_a_metric_from_a_job_that_read_web_files_traces_to_the_snapshot(web, tmp_path, monkeypatch):
    web.replies["fetch"] = (200, FETCH_REPLY)
    assert ph.main(["web", "fetch", "https://example.org/lora", "--as-of", "2025-06-01"]) == 0
    exp_dir = tmp_path / "exp" / "E1"
    (exp_dir / "web").mkdir(parents=True)
    shutil.copy(tmp_path / "web" / "W1.md", exp_dir / "web" / "W1.md")
    _measured(tmp_path, monkeypatch)

    fetched, built = _jobs(tmp_path)[0], _jobs(tmp_path)[1]
    snapshot = next(i for i in built["inputs"] if i["path"] == "web/W1.md")
    assert snapshot["sha256"] == fetched["outputs"][0]["sha256"]
    assert ph.check_results(tmp_path) == []


@pytest.mark.parametrize("reply", [(200, FETCH_REPLY, 500), (200, [1, 2]), (500, "nope")])
def test_a_broken_api_reply_is_a_failed_job_not_a_crash(web, tmp_path, capsys, reply):
    web.replies["fetch"] = reply
    assert ph.main(["web", "fetch", "https://example.org/lora"]) == 1
    job = _jobs(tmp_path)[-1]
    assert (job["kind"], job["exit_code"], job["outputs"]) == ("web", 1, [])
    assert capsys.readouterr().err.startswith("ph web:")


def test_web_needs_its_environment_before_taking_an_id(web, tmp_path, monkeypatch):
    web.replies["search"] = (200, SEARCH_REPLY)
    monkeypatch.delenv("PH_RUN_TOKEN")
    assert ph.main(["web", "search", "lora"]) == 2
    monkeypatch.setenv("PH_RUN_TOKEN", "tok")
    assert ph.main(["web", "search", "lora"]) == 0
    assert (tmp_path / "web" / "W1.json").exists() and _jobs(tmp_path)[-1]["job_id"] == "J1"


def test_web_is_not_an_experiment_id(web, tmp_path):
    web.replies["fetch"] = (200, FETCH_REPLY)
    assert ph.main(["web", "fetch", "https://example.org/lora"]) == 0
    (tmp_path / "exp" / "web" / "web").mkdir(parents=True)
    shutil.copy(tmp_path / "web" / "W1.md", tmp_path / "exp" / "web" / "web" / "W1.md")
    assert ph.main(["metric", "web", "acc", "0.99", "--from", "web/W1.md"]) == 2
    assert ph.main(["propose", "web", "why"]) == 2
    assert ph.main(["run", "web", "--", "true"]) == 2
