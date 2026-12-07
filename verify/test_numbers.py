import pytest

from verify import numbers


def values(text):
    return [(n.value, n.percent) for n in numbers.stated(text)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Exact match rose to 0.862.", [(0.862, False)]),
        ("It reached 86.2% on the held-out rows.", [(86.2, True)]),
        ("It reached 86 percent, then 5 per cent more.", [(86.0, True), (5.0, True)]),
        ("The tuned controller balanced 74,997 episodes.", [(74997.0, False)]),
        ("Ranks 4, 16 and 64 were trained.", [(16.0, False), (64.0, False)]),
        ("The learning rate was 2e-4 and then 2.0e-04.", [(0.0002, False), (0.0002, False)]),
        ("Loss stayed between 0.2-0.5.", [(0.2, False), (0.5, False)]),
        ("The change was -0.3.", [(0.3, False)]),
        ("Exact match reached .97 on the test set.", [(0.97, False)]),
        ("Exact match reached 0\\.97 on the test set.", [(0.97, False)]),
        ("Exact match reached `0.97` on the test set.", [(0.97, False)]),
        ("Results:\n```\nexact match 0.97\n```", [(0.97, False)]),
        ("Exact match reached 0\u200b.97 on the test set.", [(0.97, False)]),
        ("Exact match reached 0<!-- -->.97 on the test set.", [(0.97, False)]),
        ("Exact match reached \uff10\uff0e\uff19\uff17 on the test set.", [(0.97, False)]),
        ("Training was 3.7x faster.", [(3.7, False)]),
        ("Latency fell to 12.5ms.", [(12.5, False)]),
        ("Exact match reached\n93. That beat the base.", [(93.0, False)]),
        ("11. item", [(11.0, False)]),
        ("## 12. Results", [(12.0, False)]),
        ("It trained for 2048 steps.", [(2048.0, False)]),
        ("It trained in Qwen3-0.6B and then at 0.2-0.5.", [(0.2, False), (0.5, False)]),
        ("Run `python train.py --rank 16` or:\n```\nlr: 0.0002\n```", [(16.0, False), (0.0002, False)]),
        ("The quantity 1e400 is not a float.", [(float("inf"), False)]),
        ("Exact match reached 0.*9*7 on the test set.", [(0.97, False)]),
        ("Exact match reached 0.**9**7 on the test set.", [(0.97, False)]),
        ("Exact match reached 0.`9`7 on the test set.", [(0.97, False)]),
        ("Exact match reached 0.~~9~~7 on the test set.", [(0.97, False)]),
        ("Exact match reached &#x30;&#x2E;&#x39;&#x37; on the test set.", [(0.97, False)]),
        ("Exact match reached &#48;.97 on the test set.", [(0.97, False)]),
        ("Exact match reached 0.͏9͏7 on the test set.", [(0.97, False)]),
        ("Exact match reached 0.⃝97 on the test set.", [(0.97, False)]),
        ("EM0.97 on the test set.", [(0.97, False)]),
        ("EM-0.97 on the test set.", [(0.97, False)]),
        ("acc-86% on the test set.", [(86.0, True)]),
        ("acc-86.2% on the test set.", [(86.2, True)]),
        ("acc.97 on the test set.", [(0.97, False)]),
        ("Llama 3.1 beat it.", [(3.1, False)]),
        ("It scored 86percent and 87pct and 88pc.", [(86.0, True), (87.0, True), (88.0, True)]),
        ("It reached a value of 1999 on the test set.", [(1999.0, False)]),
        ("It stopped after 2000 steps.", [(2000.0, False)]),
        ("It stopped before 2000 episodes and by 2001 and from 2002.", [(2000.0, False), (2001.0, False), (2002.0, False)]),
    ],
)
def test_numerals_that_need_a_record(text, expected):
    assert values(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Three seeds and 2 experiments ran, 10 jobs in all.",
        "Qwen3-0.6B was trained with halo 1.3.0 on an H100 with 16GB.",
        "ResNet-50 and top-5 are names, and so is E12.",
        "The run of 2026-12-05 ended at 14:35.",
        "See https://example.org/abs/2106.09685 and arXiv:2106.09685.",
        "It was measured in 2026.",
        "1. First step\n2. Second step\n10. Tenth step",
        "It ran 3x on an H100, fit a 16GB window, and wrote in 1.3.0.",
        "In 2026 and since 2020, until 2001, during 1999; May 2025 and 2024 June.",
        # A whole number glued to letters is a name or a unit, not a stated number.
        "Latency was 125ms on 16GB, with E1, H100 and sha256.",
        "ResNet-50, top-5, Qwen3-0.6B, v1.3 and V2.1 are names.",
        "Qwen2.5, Qwen2.5-7B, Llama-3.1, Llama-3.1-8B, py3.11, Phi-3.5, GPT-4.1 and v0.9 are names.",
        # A single marker is not markup, so these state no number above ten.
        "It took 3~4 minutes on a 2*3 grid, and `2**10` is cheap.",
        "A 2*3 grid and 3~4 minutes and 2**10 states.",
        "See https://example.org/x,0.97 for it.",
        "The value is [E1:exact_match_r16], as in [S12].",
        "Run `python train.py --rank 2` or:\n```\nlr: 5\n```",
        "A [link](https://example.org/a/123.45) is not a number.",
    ],
)
def test_digits_that_state_no_number(text):
    assert values(text) == []


@pytest.mark.parametrize(
    ("text", "value", "percent"),
    [
        ("It balanced for four tenths of the episode.", 0.4, False),
        ("The gain was eleven tenths.", 1.1, False),
        ("About one half fell.", 0.5, False),
        ("It fell by a quarter.", 0.25, False),
        ("Roughly a third of the seeds failed.", 1 / 3, False),
        ("Two thirds held.", 2 / 3, False),
        ("Accuracy was zero point eight six two.", 0.862, False),
        ("Accuracy was point eight six.", 0.86, False),
        ("It gained six percent.", 6.0, True),
        ("It gained twelve point five per cent.", 12.5, True),
        ("It ran seventy-five episodes.", 75.0, False),
        ("It ran two hundred and fifty six steps.", 256.0, False),
        ("It ran a hundred steps.", 100.0, False),
        ("Three hundredths separated them.", 0.03, False),
    ],
)
def test_numbers_written_as_words(text, value, percent):
    found = numbers.stated(text)
    assert len(found) == 1, found
    assert found[0].value == pytest.approx(value) and found[0].percent is percent


@pytest.mark.parametrize(
    "text",
    [
        "At this point two of the seeds had failed.",
        "A third seed was added, and the tenth run failed.",
        "One of them, the tuned one, held in all three.",
        "On behalf of the second half of training.",
        "Hundreds of runs, a fifth experiment, the first quarter.",
    ],
)
def test_words_that_state_no_number(text):
    assert values(text) == []


def test_a_written_number_keeps_its_text_for_the_message():
    assert [n.text for n in numbers.stated("It rose to 86.2% and by four tenths.")] == ["86.2%", "four tenths"]


@pytest.mark.parametrize(
    ("text", "recorded", "ok"),
    [
        ("0.86", 0.8617, True),
        ("0.86", 0.866, False),
        ("0.9", 0.862, True),
        ("86.2%", 0.862, True),
        ("86.2%", 86.2, True),
        ("86%", 0.8617, True),
        ("74,997", 74997.0, True),
        ("75,000", 74997.0, False),
        ("four tenths", 0.41, True),
        ("four tenths", 0.46, False),
        ("a quarter", 0.2534, True),
        ("0.3", -0.3, True),
        ("2e-4", 0.0002, True),
    ],
)
def test_a_number_is_backed_by_the_value_it_rounds(text, recorded, ok):
    (number,) = numbers.stated(f"It was {text} in the end.")
    assert numbers.backed(number, numbers.pool([recorded])) is ok


def test_recorded_reads_every_numeral_of_a_command_or_config():
    assert numbers.recorded("bash experiment.sh 4 16 64 r8=../E1/out/r8/checkpoint-80") == [4, 16, 64, 8, 1, 8, 80]
    assert numbers.recorded("learning_rate: 2.0e-04\nmax_steps: 80\n") == [0.0002, 80]
    # A list without spaces reads both ways: three numbers, and one with separators.
    assert numbers.recorded("[100,200,300]") == [100, 200, 300, 100200300]
    assert 74997 in numbers.recorded("It balanced 74,997 of them.")


def test_citations_inside_code_are_not_citations():
    text = "Use `atelier cite [S1]` and [E1:loss] as in [S2].\n```\n[S3] [E2:loss]\n```"
    assert numbers.tokens(text) == ["E1:loss"]
    assert numbers.sources(text) == ["S2"]


def test_a_source_cited_in_a_group_cites_each():
    assert numbers.sources("As [S1, S2] and [S3;S4] and [S5] say, not `[S6]`.") == ["S1", "S2", "S3", "S4", "S5"]


def test_passages_are_the_quoted_strings():
    text = 'They write "rank matters little" [S2], and \u201cso it goes\u201d, and "a" "b".'
    assert numbers.passages(text) == ["rank matters little", "so it goes", "a", "b"]
    assert numbers.passages('An open \u201c quote and \u201cone more" here') == ["one more"]


def test_sentences_end_at_a_stop_before_white_space_or_at_a_line_break():
    assert numbers.sentences("It reached 0.97 [S1]. Then 12! Why?\nNo stop here\nOr there") == [
        "It reached 0.97 [S1].", "Then 12!", "Why?", "No stop here", "Or there"]


def _old_backed(number, values):
    scales = (1.0, 100.0) if number.percent else (1.0,)
    return any(abs(abs(v) - number.value / s) <= number.slack / s + 1e-12 for v in values for s in scales)


def test_backed_gives_the_answers_it_always_gave():
    values = [0.0, 0.5, -0.862, 0.855, 0.865, 0.86500001, 0.86499999, 74997.0, 2e-4, 86.2, -12.5, 3.0, 1e12, 0.1 + 0.2]
    values += [i / 8 for i in range(40)]
    pool = numbers.pool(values)
    assert pool == sorted(set(abs(v) for v in values))
    texts = ["0.86", "86%", "86.2%", "0.862", "0.865", "0.87", "74,997", "2e-4", "12.5", "0.3", "0.30", "99%", "1e12", "0.1"]
    texts += ["%.3f" % (i / 7) for i in range(60)] + ["%d%%" % i for i in range(1, 100, 3)]
    checked = 0
    for text in texts:
        for number in numbers.stated(text):
            assert numbers.backed(number, pool) == _old_backed(number, values), text
            assert numbers.backed(number, numbers.pool([])) is False
            checked += 1
    assert checked > 100


@pytest.mark.parametrize(
    ("target", "slack", "recorded"),
    [
        (1.6557449937479319e-12, 5e-13, 1.5574499374793178e-13),
        (1.2240494723983705e-12, 1e-13, 1.2404947239837047e-13),
        (1.1796667762572918e-12, 1e-13, 7.966677625729186e-14),
        (1.711918353982314e-12, 5e-13, 2.1191835398231384e-13),
    ],
)
def test_backed_agrees_on_the_edge_of_a_reach_that_float_rounding_moves(target, slack, recorded):
    number = numbers.Stated("x", target, slack, False)
    assert numbers.backed(number, numbers.pool([recorded])) == _old_backed(number, [recorded])
