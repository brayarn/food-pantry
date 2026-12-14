import json
from datetime import date

from app.evaluate import compare_main, comparison_table, evaluate, pick_cases, recheck, summarize
from app.llm import Generation, ModelUnavailable
from tests.helpers import load_sample

TODAY = date(2026, 12, 8)


class ScriptedWriter:
    """Returns one scripted reply per call; None means the server is down."""

    def __init__(self, replies):
        self.replies = list(replies)

    def write(self, messages):
        reply = self.replies.pop(0)
        if reply is None:
            raise ModelUnavailable("down")
        text, tokens, finish = reply
        return Generation(text=text, model="m", latency_ms=1000 * tokens // 10,
                          completion_tokens=tokens, finish_reason=finish)


def test_cases_are_the_busiest_zip_and_day_pairs(conn):
    load_sample(conn)
    cases = pick_cases(conn, 3)
    # 20747 has two Saturday slots; the single-slot pairs follow in ZIP order.
    assert cases == [
        {"area": "20747", "weekday": 5},
        {"area": "20707", "weekday": 5},
        {"area": "20743", "weekday": 5},
    ]


def test_evaluate_records_each_case(conn):
    load_sample(conn)
    cases = pick_cases(conn, 3)
    writer = ScriptedWriter([
        ("Visit Test Pantry Alpha on Saturday.", 100, "stop"),
        ("Visit Test Pantry Alpha on Saturday.", 250, "length"),  # Charlie is the only match
        None,
    ])
    records = evaluate(writer, conn, cases, 3.0, TODAY, progress=lambda _: None)
    assert [r["area"] for r in records] == ["20747", "20707", "20743"]
    assert records[0]["problems"] == []
    assert records[0]["pantries"] == 3  # Alpha, Bravo, and Delta (open 1-3 PM)
    assert any("does not name" in p for p in records[1]["problems"])
    assert records[1]["finish_reason"] == "length"
    assert records[2]["error"].startswith("model unavailable")


def test_summary_and_table():
    records = [
        {"area": "1", "day": "Saturday", "latency_ms": 10000, "completion_tokens": 100,
         "finish_reason": "stop", "words": 60, "problems": [], "text": "a"},
        {"area": "2", "day": "Saturday", "latency_ms": 20000, "completion_tokens": 250,
         "finish_reason": "length", "words": 180,
         "problems": ["Phone number (555) 010-9999 is not in the directory.",
                      "Time 8:30 AM does not match any listed hours."], "text": "b"},
        {"area": "3", "day": "Saturday", "error": "no pantries matched"},
    ]
    s = summarize(records)
    assert s["cases"] == "2/3"
    assert s["median_latency_s"] == "15.0"
    assert s["cut_off"] == "1/2 (50%)"
    assert s["flagged"] == "1/2 (50%)"
    assert s["wrong_phone"] == "1/2 (50%)"
    assert s["no_pantry_named"] == "0/2 (0%)"

    table = comparison_table([{"model": "org/small", "records": records},
                              {"model": "org/big", "records": records[:1]}])
    assert table.splitlines()[0] == "| | small | big |"
    assert "| Flagged by the output check | 1/2 (50%) | 0/1 (0%) |" in table


def test_compare_command_prints_table_and_examples(tmp_path, capsys):
    rec = {"area": "20747", "day": "Saturday", "latency_ms": 5000, "completion_tokens": 50,
           "finish_reason": "stop", "words": 30, "problems": [], "text": "Go to Alpha."}
    paths = []
    for name in ("org/a", "org/b"):
        path = tmp_path / f"{name.split('/')[1]}.json"
        path.write_text(json.dumps({"model": name, "max_tokens": 250, "run_at": "x", "records": [rec]}))
        paths.append(str(path))
    compare_main(paths)
    out = capsys.readouterr().out
    assert "| | a | b |" in out
    assert "--- Example: 20747, Saturday ---" in out
    assert out.count("Go to Alpha.") == 2


def test_recheck_applies_current_rules_and_labels_name_columns(conn):
    load_sample(conn)
    run = {"model": "org/m", "records": [
        {"area": "20747", "day": "Saturday", "latency_ms": 1000, "completion_tokens": 10,
         "finish_reason": "stop", "words": 5, "problems": [],
         "text": "Dear [Client's Name], visit Test Pantry Alpha."},
    ]}
    recheck(conn, [run], 3.0, TODAY)
    assert any("placeholder" in p for p in run["records"][0]["problems"])
    table = comparison_table([run], ["Qwen prompt v1"])
    assert table.splitlines()[0] == "| | Qwen prompt v1 |"
    assert "| ... leaves a [placeholder] | 1/1 (100%) |" in table
