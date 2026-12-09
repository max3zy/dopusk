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


def test_second_round_shows_developer_answers_and_asks_only_for_new_remarks(tmp_path):
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews" / "change-address.yml").write_text(
        "spec: change-address\nanswers:\n  - remark: Заказ уедет целиком\n    decision: declined\n    reason: Смысл просьбы видит только модель\n",
        encoding="utf-8")
    changed = ["demo/agent/tools.py", "reviews/change-address.yml", "reviews/gone.yml", "docs/reviews/x.yml"]
    answers = review.developer_answers(changed, root=tmp_path)
    assert "### reviews/change-address.yml" in answers and "Смысл просьбы видит только модель" in answers
    assert "gone" not in answers and "docs/reviews" not in answers

    request = review.build_request("+ строка", [], answers)
    assert "Ответы разработчика на прошлое ревью" in request and "не повторяй" in request
    assert request.index("Ответы разработчика") < request.index("## Diff")
    # Первый круг: ответов нет, и просьбы «писать только новое» в запросе тоже нет.
    assert "повторный круг" not in review.build_request("+ строка", [], review.developer_answers(["demo/agent/tools.py"], root=tmp_path))


def test_second_round_verdict_says_new_remarks():
    again = review.render("**Замечания**\n\n1. `tools.py` — новая дыра.\n", "cheap-model", "c0ffee00", [], [], second_round=True)
    assert "<!-- remarks:1 -->" in again and "на доработку, новых замечаний 1" in again
    clean = review.render("**Замечания**\n\nНовых замечаний нет.\n", "cheap-model", "c0ffee00", [], [], second_round=True)
    assert "<!-- remarks:0 -->" in clean and "новых замечаний нет" in clean and "их принимает владелец" in clean


def test_repeat_round_reviews_only_the_fixes(tmp_path):
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews" / "change-address.yml").write_text(
        "spec: change-address\nreviewed: 0483dd65\nanswers:\n  - remark: Заказ уедет целиком\n    decision: fixed\n    commit: c64c4f8\n",
        encoding="utf-8")
    changed = ["demo/agent/tools.py", "reviews/change-address.yml"]
    assert review.reviewed_commit(changed, root=tmp_path) == "0483dd65"
    assert review.reviewed_commit(["demo/agent/tools.py"], root=tmp_path) == ""

    answers = review.developer_answers(changed, root=tmp_path)
    request = review.build_request("+ правка", [], answers, "0483dd65afc7")
    assert "только правки после версии 0483dd65" in request and "к нему не возвращайся" in request
    assert "Проверка ответов" in request
    # Версии прошлого ревью в истории нет — показываем весь diff и не обещаем, что это только правки.
    whole = review.build_request("+ весь diff", [], answers, "")
    assert "## Diff\n" in whole and "только правки" not in whole and "не повторяй" in whole
    # Без ответов разработчика поле since ничего не меняет: это первый круг.
    assert "только правки" not in review.build_request("+ строка", [], "", "0483dd65")


def test_increment_is_empty_for_unknown_commit():
    assert review.increment("", ["demo/agent/tools.py"]) == ""
    assert review.increment("0000000000000000000000000000000000000000", ["demo/agent/tools.py"]) == ""
    # Кроме ответов разработчика версия ничего не меняла: смотреть не на что.
    assert review.increment("HEAD", ["reviews/change-address.yml"]) == ""


def test_third_round_does_not_look_for_first_round_fixes_in_the_new_diff():
    first = (
        "spec: change-address\nreviewed: 0483dd65\nanswers:\n"
        "  - remark: Заказ уедет целиком\n    decision: fixed\n    commit: c64c4f8\n"
    )
    second = first.replace("0483dd65", "51938c7f") + (
        "  - remark: Номер дома проверяется приблизительно\n    decision: declined\n    reason: Справочника адресов нет\n"
    )
    split = review.split_answers(second, first)
    fresh, past = split.split(review.PAST_ROUNDS)
    assert "Номер дома проверяется приблизительно" in fresh and "Справочника адресов нет" in fresh
    assert "fixed c64c4f8: Заказ уедет целиком" in past and "Заказ уедет целиком" not in fresh
    # Второй круг: на прошлой версии файла ответов ещё не было, делить нечего.
    assert review.split_answers(first, "") == ""
    # Новых ответов нет, а правки есть: ревьюер смотрит только на правки.
    assert "новых ответов нет" in review.split_answers(first, first)
    # Файл прошлой версии не читается — ответы идут целиком, как раньше.
    assert review.split_answers(second, "answers: [") == ""
