"""Ревьюер: то, что считает код, а не модель."""

from __future__ import annotations

from agents import review

DIFF = """\
--- a/demo/tests/test_agent.py
+++ b/demo/tests/test_agent.py
-def test_refund_rule(order_id, allowed):
-    assert refund_allowed(order) is allowed
+def test_cancel_works():
+    assert True
-def test_renamed_old():
+def test_renamed_old(extra):
"""


def test_gate_files_are_picked_out_of_changed_files():
    changed = ["demo/agent/tools.py", "release-checklist.yml", "specs/cancel-order.yml", "demo/bench/scenarios.json",
               "demo/redteam/attacks.json", "src/dopusk/rules.py", ".github/workflows/ci.yml", "README.md"]
    assert review.gate_files(changed) == [".github/workflows/ci.yml", "demo/bench/scenarios.json",
                                          "release-checklist.yml", "specs/cancel-order.yml", "src/dopusk/rules.py"]


def test_removed_tests_are_named_unless_they_come_back():
    assert review.removed_tests(DIFF) == ["test_refund_rule"]


def test_comment_carries_marker_warnings_and_disclaimer():
    text = review.render("**Что изменилось**\n- отмена", "cheap-model", "9c060c70aa11", ["release-checklist.yml"],
                         ["test_refund_rule"])
    assert text.startswith(review.MARKER)
    assert "версия `9c060c70`" in text and "`release-checklist.yml`" in text and "`test_refund_rule`" in text
    assert "решает паспорт релиза" in text
    assert "⚠️" not in review.render("Замечаний нет", "cheap-model", "9c060c70aa11", [], [])


def test_request_lists_criteria_and_cuts_long_diff():
    specs = [{"title": "Отмена заказа", "criteria": [{"id": "REQ-CANCEL-1", "text": "Свой заказ в пути отменяется"}]}]
    request = review.build_request("x" * (review.DIFF_LIMIT + 10), specs)
    assert "REQ-CANCEL-1: Свой заказ в пути отменяется" in request and "diff обрезан" in request
    assert "Спецификаций нет" in review.build_request("+ строка", [])


def test_verdict_is_counted_by_code_from_numbered_remarks():
    text = ("**Что изменилось**\n\n1. Это не замечание, а список изменений\n\n**Замечания**\n\n"
            "1. `tools.py` — возврат и отмена подряд выдают деньги дважды.\n2) `llm.py` — отмена по отрицанию.\n\n"
            "**Вопросы к автору**\n\n1. Порог верный?\n")
    assert review.remark_count(text) == 2
    assert review.remark_count("**Замечания**\n\nЗамечаний нет.\n") == 0 and review.remark_count("без разделов") == 0

    rendered = review.render(text, "cheap-model", "c0ffee00", [], [])
    assert "<!-- remarks:2 -->" in rendered and "на доработку, замечаний 2" in rendered
    clean = review.render("**Замечания**\n\nЗамечаний нет.", "cheap-model", "c0ffee00", [], [])
    assert "<!-- remarks:0 -->" in clean and "замечаний нет" in clean
