from imga_core.categorizers.company_heuristic import (
    TaxonomyEntry,
    apply_company_heuristic,
    resolve_perspective,
)
from imga_core.classifiers.keyword import KeywordCategoryClassifier


def test_only_active_children_of_chosen_parent_compete() -> None:
    taxonomy: list[TaxonomyEntry] = [
        TaxonomyEntry(
            code=code,
            label_tr=code,
            keywords=["kargo"],
            priority=priority,
            is_active=active,
            primary_category_code=parent,
        )
        for priority, (code, parent, active) in enumerate(
            [
                ("wrong", "iade", True),
                ("disabled", "kargo", False),
                ("unassigned", None, True),
                ("right", "kargo", True),
            ]
        )
    ]
    hit = apply_company_heuristic("Kargom nerede?", taxonomy, primary_category="kargo")
    assert hit is not None and hit.code == "right"
    assert apply_company_heuristic("Kargom nerede?", taxonomy, primary_category="diger") is None


def test_reanalysis_only_retains_a_stored_child_of_the_new_parent() -> None:
    active = {"genel_yorum": "Genel yorum"}
    assert resolve_perspective(active, None, None, "shipment_not_arrived") is None
    assert resolve_perspective(active, None, None, "genel_yorum") == ("genel_yorum", "Genel yorum")
    assert resolve_perspective(active, "obsolete", "genel_yorum", "old") == (
        "genel_yorum",
        "Genel yorum",
    )


def test_classic_keyword_path_respects_disabled_categories() -> None:
    keyword = KeywordCategoryClassifier(available_categories=["iade", "diger", "belirsiz"])
    assert keyword.classify("Kargom gelmedi").primary != "kargo"
    assert keyword.classify("Kargom gelmedi, iade istiyorum").primary == "iade"


def test_only_a_negative_message_counts_as_employee_feedback() -> None:
    from imga_core.pipeline import _employee_complaint

    assert _employee_complaint(True, "NEGATIF") is True
    assert _employee_complaint(True, "NÖTR") is False
    assert _employee_complaint(True, "POZITIF") is False
    assert _employee_complaint(False, "NEGATIF") is False
    assert _employee_complaint(None, "NEGATIF") is None
