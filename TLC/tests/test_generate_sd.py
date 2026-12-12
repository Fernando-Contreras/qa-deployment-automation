"""generate_sd: que bloques piden SD y cuando un SD ya se disparo (sin red)."""

import generate_sd as g

DAILY = """## **T2.3.56 — 99CI**
---
🔄 **IN PROGRESS**:
[**101QA**](https://sdci.example.com/job/SD.PROJECT/job/tlccw101_qa/job/Deploy-Parallel/) (T2.3.56)

---
Environment lists:
- T2.3.56 → 101


---

## **T2.3.57 — 46CI**
---
🔄 **IN PROGRESS**:
[**32QA**](https://sdci.example.com/job/SD.PROJECT/job/tlccw32_qa/job/Deploy-Parallel/) (T2.3.57)

---
Environment lists:
- T2.3.57 → 32

---

## **CI_23 — Build**
---
Environment lists:
- CI_23 → COM14
file://fileserver/ftp/x/SD/sd-release-x-T3.1.4.yaml
"""

NOW = 1_800_000_000_000
HOUR = 3600 * 1000


def build(number, env, hours_ago, result="SUCCESS", building=False):
    return {
        "number": number,
        "displayName": f"#{number} - fired by Alguien - Env # {env}",
        "timestamp": NOW - int(hours_ago * HOUR),
        "result": None if building else result,
        "building": building,
    }


def test_only_blocks_without_sd_are_missing():
    missing = g.blocks_missing_sd(DAILY)
    assert [m["header"] for m in missing] == ["## **T2.3.56 — 99CI**", "## **T2.3.57 — 46CI**"]


def test_job_candidates_for_cw_and_com():
    assert g.job_candidates("## **T2.3.56 — 99CI**") == [
        "tlccw99_ci", "tlccw99_qa", "tlccom99_ci", "tlccom99_qa"
    ]
    assert g.job_candidates("## **CI_23 — Build**") == ["tlccom23_ci", "tlccom23_qa"]
    assert g.job_candidates("## **T9.9 — sin ci**") == []


def test_recent_build_counts_whoever_fired_it():
    builds = [build(2620, "tlccw40_ci", 1), build(2621, "tlccw99_ci", 2)]
    found = g.recent_build_for(["tlccw99_ci", "tlccw99_qa"], builds, NOW)
    assert found["number"] == 2621


def test_38ci_falls_back_to_the_com_env():
    cands = g.job_candidates("## **38CI — Latest Build**")
    assert g.pick_job(cands, ["tlccw40_ci", "tlccom38_qa"]) == "tlccom38_qa"
    assert g.recent_build_for(cands, [build(2630, "tlccom38_qa", 1)], NOW)["number"] == 2630


def test_old_build_does_not_count():
    assert g.recent_build_for(["tlccw99_ci"], [build(1, "tlccw99_ci", 13)], NOW) is None
    # El umbral se puede bajar por corrida (--hours).
    assert g.recent_build_for(["tlccw99_ci"], [build(1, "tlccw99_ci", 7)], NOW, hours=6) is None


def test_build_from_6h42_ago_counts_with_the_default_threshold():
    # #2714 (4:12 PM) vs #2720 (10:54 PM): con 6 h se re-disparo.
    assert g.recent_build_for(["tlccom38_qa"], [build(2714, "tlccom38_qa", 6.7)], NOW)


def test_any_recent_build_counts_whatever_its_result():
    for result in ("UNSTABLE", "FAILURE", "ABORTED"):
        assert g.recent_build_for(["tlccw99_ci"], [build(1, "tlccw99_ci", 1, result)], NOW)
    assert g.recent_build_for(["tlccw99_ci"], [build(2, "tlccw99_ci", 0.1, building=True)], NOW)


def test_pick_job_prefers_ci_then_falls_back_to_qa():
    options = ["tlccw40_ci", "tlccw46_qa", "tlccw99_ci"]
    assert g.pick_job(["tlccw99_ci", "tlccw99_qa"], options) == "tlccw99_ci"
    assert g.pick_job(["tlccw46_ci", "tlccw46_qa"], options) == "tlccw46_qa"
    assert g.pick_job(["tlccw7_ci", "tlccw7_qa"], options) is None
