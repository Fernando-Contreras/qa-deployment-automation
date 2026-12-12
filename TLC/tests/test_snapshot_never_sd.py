"""Un env de snapshot nunca debe recibir un SD file ni acabar en sdci."""

import COM_Envs as com
import Daily_Envs_Plan as plan

SNAPSHOT_LINK = (
    "https://snapci.example.com/job/SD.PROJECT/job/tlccom46_qa/job/TLC-Create-Eatlon-Snapshot/"
)
SD_FILE = "file://storage/Releases/T3.1.7/SD/sd-T3.1.7.yaml"


def test_snapshot_link_with_an_sd_file_is_blocked():
    deployment = {"url": SNAPSHOT_LINK, "patch": SD_FILE, "patch_source": "block"}

    assert "snapshot" in plan.payload_problem(deployment)


def test_snapshot_link_with_its_snapshot_is_fine():
    deployment = {"url": SNAPSHOT_LINK, "patch": "env/x_nitro_snapshot_ci_20261126_T5", "patch_source": "env_list"}

    assert plan.payload_problem(deployment) is None


def test_snapshot_link_never_falls_back_to_sdci():
    urls = com.candidate_build_urls(SNAPSHOT_LINK, "46", snapshot_mode=False)

    assert all("snapci" in url for url in urls)
    assert any("Restore-Eatlon-SnapShot" in url for url in urls)
