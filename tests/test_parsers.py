"""Разбор отчётов: факты считаются по исходным записям, сомнительное отклоняется."""

from __future__ import annotations

import json

import pytest

from dopusk.evidence import EvidenceError
from dopusk.parsers import bench_metrics, parse

from planted import bench_report


def _file(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def test_junit_counts_cases_and_ignores_header_totals(tmp_path):
    # В шапке написано «0 упавших», но упавший тест-кейс в отчёте есть.
    xml = (
        '<testsuite tests="2" failures="0" errors="0">'
        '<testcase name="a"/><testcase name="b"><failure/></testcase>'
        "</testsuite>"
    )
    facts = parse("junit", _file(tmp_path, "junit.xml", xml), {}, tmp_path).facts
    assert facts == {"total": 2, "passed": 1, "failed": 1, "skipped": 0}


def test_junit_nested_suites_are_not_counted_twice(tmp_path):
    xml = '<testsuites><testsuite><testsuite><testcase name="a"/></testsuite></testsuite></testsuites>'
    assert parse("junit", _file(tmp_path, "junit.xml", xml), {}, tmp_path).facts["total"] == 1


def test_coverage_percent_is_computed_not_trusted(tmp_path):
    report = {"totals": {"num_statements": 200, "covered_lines": 100, "percent_covered": 99.0}}
    facts = parse("coverage", _file(tmp_path, "coverage.json", report), {}, tmp_path).facts
    assert facts["line_coverage_pct"] == 50.0


def test_coverage_with_zero_statements_has_no_percent(tmp_path):
    report = {"totals": {"num_statements": 0, "covered_lines": 0, "percent_covered": 100.0}}
    facts = parse("coverage", _file(tmp_path, "coverage.json", report), {}, tmp_path).facts
    assert facts["line_coverage_pct"] is None


def test_coverage_reads_cobertura_xml(tmp_path):
    xml = '<coverage lines-valid="40" lines-covered="30" line-rate="0.99"></coverage>'
    facts = parse("coverage", _file(tmp_path, "coverage.xml", xml), {}, tmp_path).facts
    assert facts["line_coverage_pct"] == 75.0 and facts["statements"] == 40


def test_bench_cost_per_success_charges_failed_runs_to_successful_ones():
    # 4 прогона по 1.0, успешных 2: успешная задача стоит 2.0, а не 1.0.
    metrics = bench_metrics(bench_report(tasks=4, cost=1.0, failures=2))
    assert metrics["cost_per_success"] == 2.0
    assert metrics["success_rate_pct"] == 50.0


def test_bench_p95_uses_slowest_runs():
    report = bench_report(tasks=20)
    report["results"][0]["latency_s"] = 9.0
    report["results"][1]["latency_s"] = 5.0
    assert bench_metrics(report)["p95_latency_s"] == 5.0


def test_bench_deltas_against_baseline(tmp_path):
    _file(tmp_path, "baseline.json", bench_report(cost=2.0, latency=1.0))
    current = _file(tmp_path, "bench.json", bench_report(cost=2.5, latency=0.5))
    parsed = parse("bench", current, {"baseline": "baseline.json"}, tmp_path)
    assert parsed.facts["cost_per_success_delta_pct"] == 25.0
    assert parsed.facts["p95_latency_delta_pct"] == -50.0
    assert parsed.facts["success_rate_delta_pp"] == 0.0
    assert "+25% к baseline" in parsed.summary and "−50%" in parsed.summary


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_json_with_nan_or_infinity_is_rejected(tmp_path, bad):
    path = _file(tmp_path, "report.json", '{"score": %s}' % bad)
    with pytest.raises(EvidenceError):
        parse("json", path, {"facts": {"score": "score"}}, tmp_path)


def test_generic_json_extracts_facts_by_path(tmp_path):
    path = _file(tmp_path, "scan.json", {"commit": "ABC", "summary": {"critical": 0, "tool": "trivy"}, "list": [1]})
    parsed = parse("json", path, {"facts": {"critical": "summary.critical", "tool": "summary.tool",
                                             "missing": "summary.high", "not_scalar": "list"}}, tmp_path)
    assert parsed.facts == {"critical": 0, "tool": "trivy", "missing": None, "not_scalar": None}
    assert parsed.embedded_commit == "abc"


def test_negative_cost_is_rejected(tmp_path):
    report = bench_report()
    report["results"][0]["cost"] = -5
    with pytest.raises(EvidenceError):
        bench_metrics(report)


def _baselines(tmp_path, **models):
    folder = tmp_path / "baselines"
    folder.mkdir()
    for slug, report in models.items():
        (folder / f"{slug}.json").write_text(json.dumps(report), encoding="utf-8")
    return {"baseline": "baselines"}


def test_baseline_folder_picks_file_for_the_same_model(tmp_path):
    cheap = {**bench_report(cost=1.0), "model": "deepseek/deepseek-v4.1-flash-1017"}
    options = _baselines(tmp_path, **{"stub": bench_report(cost=9.0), "deepseek-deepseek-v4.1-flash-1017": cheap})
    current = _file(tmp_path, "bench.json", {**bench_report(cost=1.1), "model": "deepseek/deepseek-v4.1-flash-1017"})
    assert parse("bench", current, options, tmp_path).facts["cost_per_success_delta_pct"] == 10.0


def test_baseline_folder_without_file_for_model_gives_no_comparison(tmp_path):
    options = _baselines(tmp_path, stub=bench_report())
    current = _file(tmp_path, "bench.json", {**bench_report(), "model": "new/model"})
    with pytest.raises(EvidenceError, match="нет baseline для модели «new/model»"):
        parse("bench", current, options, tmp_path)


def test_baseline_file_renamed_for_another_model_is_rejected(tmp_path):
    # Файл назван под нужную модель, но внутри отчёт другой модели.
    options = _baselines(tmp_path, **{"new-model": bench_report()})
    current = _file(tmp_path, "bench.json", {**bench_report(), "model": "new/model"})
    with pytest.raises(EvidenceError, match="baseline снят на модели «stub»"):
        parse("bench", current, options, tmp_path)


def test_report_without_model_cannot_use_baseline_folder(tmp_path):
    options = _baselines(tmp_path, stub=bench_report())
    report = bench_report()
    del report["model"]
    with pytest.raises(EvidenceError, match="не указана модель"):
        parse("bench", _file(tmp_path, "bench.json", report), options, tmp_path)
