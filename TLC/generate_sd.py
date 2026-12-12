"""
generate_sd: antes de cosechar SDs, revisa cuales bloques de Daily_Envs.txt
todavia no tienen SD y, si el SD de su CI no se ha generado hace poco en
Jenkins (job Common/Generate-SD), lo dispara.

    bloque "T2.3.56 - 99CI"  -> job tlccw99_ci   (o tlccw99_qa si no hay _ci)
    bloque "CI_23 - Build"   -> job tlccom23_ci  (o tlccom23_qa)

"Hace poco" = las ultimas RECENT_HOURS horas, sin importar quien lo disparo
(el correo les llega a todos). Se compara con el timestamp en epoch que da la
API de Jenkins, asi que la zona horaria del servidor no estorba.
El resultado del build no importa (uno UNSTABLE tambien manda su SD): se
muestra en el aviso y, si de verdad fallo, lo vuelves a disparar tu.

SD_Harvest.py lo llama solo; no se corre suelto.
"""

import re
import time

import tlc_config
from SD_Harvest import ENV_LISTS_RE, block_spans

# Con 6 h se re-disparo un SD que tenia 6 h 42 min; 12 cubre un dia de trabajo
# normal. Se puede cambiar por corrida con: SD_Harvest.py --hours N
RECENT_HOURS = 12

GENERATE_SD_URL = f"{tlc_config.SDCI}{tlc_config.JENKINS_FOLDER}job/Common/job/Generate-SD/"
BUILD_FORM_URL = GENERATE_SD_URL + "build?delay=0sec"
BUILDS_API_URL = (
    GENERATE_SD_URL
    + "api/json?tree=builds[number,displayName,timestamp,result,building]{0,80}"
)

CW_CI_RE = re.compile(r"(?<![\w])(\d+)CI\b", re.IGNORECASE)   # "99CI"
COM_CI_RE = re.compile(r"\bCI_(\d+)\b", re.IGNORECASE)         # "CI_23"
DISPLAY_ENV_RE = re.compile(r"Env\s*#\s*([\w.-]+)", re.IGNORECASE)


# -------------------------
# Que bloques piden SD (puro, sin red)
# -------------------------
def block_has_sd(block_text):
    """True si el bloque ya trae su linea file://... en 'Environment lists:'."""
    in_lists = False
    for line in block_text.splitlines():
        if ENV_LISTS_RE.match(line):
            in_lists = True
        elif in_lists and line.strip().lower().startswith("file:"):
            return True
    return False


def job_candidates(header):
    """Nombres de job posibles para el CI del encabezado (el primero es el preferido)."""
    com = COM_CI_RE.search(header)
    if com:
        return [f"tlccom{com.group(1)}_ci", f"tlccom{com.group(1)}_qa"]
    cw = CW_CI_RE.search(header)
    if cw:
        n = cw.group(1)
        # "38CI" puede ser un env cw (tlccw38_*) o uno com (tlccom38_*): el
        # encabezado no lo dice, asi que se prueba cw primero y luego com.
        return [f"tlccw{n}_ci", f"tlccw{n}_qa", f"tlccom{n}_ci", f"tlccom{n}_qa"]
    return []


def blocks_missing_sd(text):
    """[{header, candidates}] de los bloques que aun no tienen SD en el archivo."""
    missing = []
    for start, end in block_spans(text):
        block = text[start:end]
        if block_has_sd(block):
            continue
        header = block.splitlines()[0].strip()
        missing.append({"header": header, "candidates": job_candidates(header)})
    return missing


# -------------------------
# Que ya se disparo (puro, sin red)
# -------------------------
def recent_build_for(candidates, builds, now_ms, hours=RECENT_HOURS):
    """El build mas reciente de alguno de los jobs en las ultimas `hours` horas, o None.

    builds: lista de la API de Jenkins (number, displayName, timestamp, result, building).
    """
    wanted = {c.lower() for c in candidates}
    since = now_ms - hours * 3600 * 1000
    best = None
    for build in builds:
        env = DISPLAY_ENV_RE.search(build.get("displayName") or "")
        if not env or env.group(1).lower() not in wanted:
            continue
        if build.get("timestamp", 0) < since:
            continue
        if best is None or build["timestamp"] > best["timestamp"]:
            best = build
    return best


def pick_job(candidates, options):
    """Primer candidato que exista en el select del formulario, o None."""
    available = {o.strip().lower(): o.strip() for o in options}
    for cand in candidates:
        if cand.lower() in available:
            return available[cand.lower()]
    return None


def age_text(timestamp_ms, now_ms):
    minutes = max(0, int((now_ms - timestamp_ms) / 60000))
    return f"hace {minutes // 60} h {minutes % 60} min"


# -------------------------
# Jenkins (Playwright)
# -------------------------
async def _open_logged_in(pw):
    from jenkins_web import JenkinsForm, new_context_with_session, persist_session, saved_session
    from nc_credentials import get_credentials

    username, password = get_credentials("jenkins", default_username=tlc_config.JENKINS_DEFAULT_USER)
    form = JenkinsForm("SD ", username, password)

    browser = await pw.chromium.launch(headless=True)
    context = await new_context_with_session(browser, saved_session())
    page = await context.new_page()
    await page.goto(GENERATE_SD_URL, wait_until="domcontentloaded", timeout=60000)
    if await form.login_if_needed(page):
        await page.goto(GENERATE_SD_URL, wait_until="domcontentloaded", timeout=60000)
    await persist_session(context)
    return browser, page, form


async def _trigger(page, form, job, index, total):
    await page.goto(BUILD_FORM_URL, wait_until="domcontentloaded", timeout=60000)
    await form.wait_for_job_form(page)
    select = page.locator('select[name="value"]').first
    await select.select_option(job)
    if await select.input_value() != job:
        raise RuntimeError(f"el select no quedo en {job}")
    await form.click_build(page, job, index, total)


async def ensure_sds_generated(text, hours=RECENT_HOURS, dry_run=False):
    """Dispara los SDs que faltan y no se han generado hace poco.

    Regresa [(header, job, estado, detalle)] de los bloques sin SD, con estado
    en 'triggered' | 'would_trigger' | 'recent' | 'no_job' | 'error'.
    """
    from playwright.async_api import async_playwright

    missing = blocks_missing_sd(text)
    if not missing:
        return []

    results = []
    async with async_playwright() as pw:
        browser, page, form = await _open_logged_in(pw)
        try:
            from jenkins_web import fetch_json_from_browser

            builds = (await fetch_json_from_browser(page, BUILDS_API_URL)).get("builds", [])
            now_ms = int(time.time() * 1000)

            to_trigger = []
            for item in missing:
                header, cands = item["header"], item["candidates"]
                if not cands:
                    results.append((header, None, "no_job", "no pude sacar el CI del encabezado"))
                    continue
                recent = recent_build_for(cands, builds, now_ms, hours)
                if recent:
                    env = DISPLAY_ENV_RE.search(recent["displayName"]).group(1)
                    state = "en curso" if recent.get("building") else recent.get("result")
                    results.append((header, env, "recent",
                                    f"#{recent['number']} {age_text(recent['timestamp'], now_ms)}, {state}"))
                else:
                    to_trigger.append(item)

            if to_trigger:
                await page.goto(BUILD_FORM_URL, wait_until="domcontentloaded", timeout=60000)
                await form.wait_for_job_form(page)
                options = await page.locator('select[name="value"] option').all_text_contents()

                jobs = []
                for item in to_trigger:
                    job = pick_job(item["candidates"], options)
                    if job is None:
                        results.append((item["header"], None, "no_job",
                                        f"ninguno de {item['candidates']} esta en Generate-SD"))
                    else:
                        jobs.append((item["header"], job))

                for i, (header, job) in enumerate(jobs, start=1):
                    if dry_run:
                        results.append((header, job, "would_trigger", "dry-run"))
                        continue
                    try:
                        await _trigger(page, form, job, i, len(jobs))
                        results.append((header, job, "triggered", "build enviado"))
                    except Exception as exc:
                        results.append((header, job, "error", str(exc)))
        finally:
            await browser.close()
    return results
