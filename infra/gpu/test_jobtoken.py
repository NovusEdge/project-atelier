import importlib.util
import pathlib
import time

spec = importlib.util.spec_from_file_location("jobtoken", pathlib.Path(__file__).parent / "jobtoken.py")
jobtoken = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jobtoken)

FETCH = {"use": "fetch", "run": "r1", "exp": "E1"}


def test_a_token_is_good_only_for_its_use_under_its_secret():
    token = jobtoken.mint(b"s", {**FETCH, "exp_at": time.time() + 60})
    assert jobtoken.verify(b"s", token, "fetch")["exp"] == "E1"
    assert jobtoken.verify(b"s", token, "job") is None
    assert jobtoken.verify(b"other", token, "fetch") is None
    assert jobtoken.verify(b"", token, "fetch") is None  # a box without a secret takes nothing


def test_an_expired_or_unsafe_token_is_refused():
    assert jobtoken.verify(b"s", jobtoken.mint(b"s", {**FETCH, "exp_at": time.time() - 1}), "fetch") is None
    unsafe = jobtoken.mint(b"s", {**FETCH, "exp": "../E2", "exp_at": time.time() + 60})
    assert jobtoken.verify(b"s", unsafe, "fetch") is None
    good = jobtoken.mint(b"s", {**FETCH, "exp_at": time.time() + 60})
    for bad in ("", "x", "a.b.c", good + "!!!!", jobtoken.mint(b"s", {**FETCH, "exp_at": True})):
        assert jobtoken.verify(b"s", bad, "fetch") is None


def test_a_data_token_names_its_dataset():
    put = jobtoken.mint(b"s", {"use": "put", "run": "r1", "name": "roll", "exp_at": time.time() + 60})
    assert jobtoken.verify(b"s", put, "put")["name"] == "roll"
    assert jobtoken.verify(b"s", put, "get") is None
    bad = jobtoken.mint(b"s", {"use": "get", "run": "r1", "name": "../x", "exp_at": time.time() + 60})
    assert jobtoken.verify(b"s", bad, "get") is None
