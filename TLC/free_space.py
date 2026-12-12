"""
free_space.py
=============

Libera espacio en disco de un env desde MIA (compound 'Set up logs clean up'),
una vez para EAST y otra para WEST, y al final le hace REBUILD al deployment
que había fallado por falta de espacio.

Lo dispara solo Deployment_Defect.py cuando el log del fallo es de free space
("[ERROR] There is not enough free space on hard drive", etc.), en vez de crear
un defect. También se puede correr a mano.

Uso:
    py free_space.py                       # te pregunta los envs
    py free_space.py 67qa                  # un env
    py free_space.py 67qa 12qa             # varios
    py free_space.py 67qa=https://sdci.../Deploy-Parallel/163   # con el build a rebuildear
    py free_space.py 67qa --no-rebuild     # solo limpiar, sin rebuild

Si no le das el build, busca el link del env en Daily_Envs.txt (el job
.../Deploy-Parallel/) y rebuildea su lastBuild.

Navegador visible (no headless), se cierra solo cuando termina. Si algo falla
reintenta (Rerun del cycle, o rehace el flujo), igual que E2E.
"""

import asyncio
import re
import sys
import time

from playwright.async_api import async_playwright, Page

import tlc_config
import E2E_Flow1_Till_Billing as e2e
from nc_credentials import get_credentials

MIA_URL = (
    "https://atp.example.com/project/"
    "00000000-0000-4000-8000-000000000001/mia/execution"
)

COMPOUND_SEARCH = "set up"
COMPOUND_NAME = "Set up logs clean up"
LAST_STEP = "Upload clean up script"
STEP_NAMES = ("Select Tenant for all processes", "Remove old logs", LAST_STEP)
TENANTS = ("EAST", "WEST")

RUN_TIMEOUT_SECONDS = 900      # tope por ejecución
POLL_SECONDS = 3
MAX_ATTEMPTS = 3               # veces que se rehace el flujo completo
MAX_RERUNS = 2                 # Rerun del cycle dentro de un mismo intento
STAGGER_SECONDS = 2.0

ENV_RE = re.compile(r"^(?:tlc[a-z]*)?(\d+)(?:_?(qa|ci))?$", re.IGNORECASE)

# Mide, dentro del DOM, de qué color está pintada la fila de cada step
# (verde = passed, rojo = failed). Mismo criterio que se ve en el screenshot.
STEP_STATUS_JS = """
(labels) => {
  const parse = (c) => { const m = c.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?/);
                         return m ? [+m[1], +m[2], +m[3], m[4] === undefined ? 1 : +m[4]] : null; };
  const kind = (rgb) => {
    if (!rgb || rgb[3] < 0.5) return null;
    const [r, g, b] = rgb;
    if (g > 140 && r < 130 && b < 130 && g - r > 50) return 'passed';
    if (r > 150 && g < 110 && b < 110 && r - g > 60) return 'failed';
    return null;
  };
  const out = {};
  for (const label of labels) {
    out[label] = 'none';
    const leaves = [...document.querySelectorAll('body *')].filter(
      e => e.children.length === 0 && e.textContent.trim() === label);
    for (const el of leaves) {
      let node = el, found = null;
      for (let i = 0; i < 8 && node && !found; i++, node = node.parentElement)
        found = kind(parse(getComputedStyle(node).backgroundColor));
      if (found) { out[label] = found; break; }
      out[label] = 'present';
    }
  }
  return out;
}
"""


# -------------------------
# Helpers
# -------------------------
def parse_env(text: str):
    """'67qa' / '67' / 'tlccw67_qa' -> ('67', 'qa'). None si no se entiende."""
    m = ENV_RE.match(text.strip())
    if not m:
        return None
    return m.group(1), (m.group(2) or "qa").lower()


def env_label(num: str, suffix: str) -> str:
    return f"{num}{suffix.upper()}"


def parse_targets(tokens):
    """['67qa', '12qa=https://...'] -> [(num, suffix, url_o_None), ...] sin repetir."""
    targets, seen = [], set()
    for token in tokens:
        name, _, url = token.partition("=")
        parsed = parse_env(name)
        if not parsed:
            print(f"⚠ No entendí el env '{name}'; lo ignoro.")
            continue
        if parsed in seen:
            continue
        seen.add(parsed)
        targets.append((*parsed, url.strip() or None))
    return targets


def find_job_url_in_daily(num: str, suffix: str):
    """Link del job del env en Daily_Envs.txt (la línea [**67QA**](url) ...)."""
    path = tlc_config.DAILY_ENVS_PATH
    if not path.exists():
        return None
    want = env_label(num, suffix).lstrip("0") or "0"
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"^\s*\[\*\*(?P<label>[^\]]+?)\*\*\]\((?P<url>[^)\s]+)\)", line)
            if m and m.group("label").upper().lstrip("0") == want:
                return m.group("url")
    except Exception:
        pass
    return None


def rebuild_target(url: str) -> str:
    """Build al que se le da Rebuild: el que venga, o el lastBuild del job."""
    url = re.sub(r"/(consoleFull|consoleText|console)/?$", "", url.rstrip("/"))
    last = url.rsplit("/", 1)[-1]
    if last.isdigit() or last in ("lastBuild", "lastFailedBuild", "lastCompletedBuild"):
        return url + "/"
    return url + "/lastBuild/"


async def step_status(page: Page) -> dict:
    """Estado por step, combinando la página y sus iframes (gana lo definitivo)."""
    merged = {name: "none" for name in STEP_NAMES}
    rank = {"none": 0, "present": 1, "passed": 2, "failed": 3}
    for target in [page, *page.frames[1:]]:
        try:
            res = await target.evaluate(STEP_STATUS_JS, list(STEP_NAMES))
        except Exception:
            continue
        for name, state in res.items():
            if rank.get(state, 0) > rank[merged[name]]:
                merged[name] = state
    return merged


async def click_first(page: Page, locator_factory, timeout=20):
    """Click al primer match de la página o de sus iframes; True si hubo."""
    end = time.time() + timeout
    while time.time() < end:
        for target in [page, *page.frames[1:]]:
            try:
                loc = locator_factory(target)
                if await loc.count() > 0:
                    await loc.first.scroll_into_view_if_needed()
                    await loc.first.click()
                    return True
            except Exception:
                pass
        await asyncio.sleep(0.4)
    return False


# -------------------------
# Una ejecución (un env, un tenant)
# -------------------------
async def open_compound(page: Page, num: str, suffix: str, tenant: str, log):
    await page.goto(MIA_URL, timeout=300000)
    await e2e.handle_basic_auth(page)

    env_input = await e2e.find_input_for_label_across_frames(page, "Environment", timeout_seconds=120)
    if not env_input:
        env_input = page.locator("input.ux-reference-field__input").first
    await e2e.click_and_fill(env_input, num)
    await asyncio.sleep(0.4)

    option = re.compile(rf"^\s*tlc[a-z]*{int(num)}_{suffix}\s*$", re.IGNORECASE)
    option_loose = re.compile(rf"tlc[a-z]*0*{int(num)}_{suffix}", re.IGNORECASE)
    if not (await e2e.find_and_click_env_option(page, option, timeout_seconds=10)
            or await e2e.find_and_click_env_option(page, option_loose, timeout_seconds=10)):
        raise RuntimeError(f"No encontré el env {env_label(num, suffix)} en la lista")
    log(f"🌐 Env {env_label(num, suffix)} seleccionado")
    await asyncio.sleep(1.5)   # la UI rearma el panel al elegir env

    search = page.locator("input.ux-search-field__input").first
    await search.wait_for(state="visible", timeout=60000)
    await search.click()
    await search.fill(COMPOUND_SEARCH)
    await asyncio.sleep(1)

    caption = re.compile(rf"^\s*{re.escape(COMPOUND_NAME)}\s*$", re.IGNORECASE)
    if not await click_first(page, lambda t: t.locator("div.mia-execution__menu-item-caption").filter(has_text=caption), 30):
        raise RuntimeError(f"No encontré el compound '{COMPOUND_NAME}'")
    log(f"📂 Compound '{COMPOUND_NAME}' abierto")
    await asyncio.sleep(1.5)

    # EAST ya viene seleccionado; solo se cambia si toca otro.
    tenant_input = await e2e.find_input_for_label_across_frames(page, "tenant", timeout_seconds=60)
    if not tenant_input:
        raise RuntimeError("No encontré el campo tenant")
    current = ""
    try:
        current = (await tenant_input.input_value()).strip().upper()
    except Exception:
        pass
    if current != tenant:
        await tenant_input.scroll_into_view_if_needed()
        await tenant_input.click()
        await asyncio.sleep(0.4)
        if not await e2e.find_and_click_env_option(page, tenant, timeout_seconds=15):
            raise RuntimeError(f"No pude elegir el tenant {tenant}")
        await asyncio.sleep(0.8)
    log(f"🏷  Tenant {tenant}")

    if not await click_first(page, lambda t: t.get_by_role("button", name="Execute"), 30):
        raise RuntimeError("No encontré el botón Execute")
    log("▶️ Execute clicked")


async def wait_until_passed(page: Page, log):
    """True cuando 'Upload clean up script' sale en verde. Si algún step se pone
    rojo intenta Rerun; si no se puede, truena para que se rehaga el flujo."""
    start = time.time()
    reruns = 0
    while time.time() - start < RUN_TIMEOUT_SECONDS:
        status = await step_status(page)
        if status[LAST_STEP] == "passed":
            log(f"✅ {LAST_STEP}: passed ({int(time.time() - start)}s)")
            return True

        if "failed" in status.values():
            failed = [n for n, s in status.items() if s == "failed"]
            log(f"❌ Step en rojo: {', '.join(failed)}")
            if reruns < MAX_RERUNS and await e2e.try_rerun(page):
                reruns += 1
                log(f"🔁 Rerun disparado ({reruns}/{MAX_RERUNS})")
                await asyncio.sleep(10)
                continue
            raise RuntimeError("El compound falló y no hubo Rerun disponible")

        await asyncio.sleep(POLL_SECONDS)

    raise RuntimeError(f"Timeout de {RUN_TIMEOUT_SECONDS}s esperando '{LAST_STEP}'")


async def run_tenant(context, num, suffix, tenant, stagger, tag):
    def log(msg):
        print(f"{tag} {msg}")

    if stagger:
        await asyncio.sleep(stagger)

    page = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            if page is None or page.is_closed():
                page = await context.new_page()
            log(f"▶️ Intento {attempt}/{MAX_ATTEMPTS} — {env_label(num, suffix)} {tenant}")
            await open_compound(page, num, suffix, tenant, log)
            await wait_until_passed(page, log)
            try:
                await page.close()     # terminó: se cierra la tab
            except Exception:
                pass
            return True
        except Exception as exc:
            log(f"⚠️ {exc}")
            if attempt == MAX_ATTEMPTS:
                log("🛑 Sin más intentos; dejo la tab abierta para que la revises.")
                return False
            await asyncio.sleep(3)
    return False


# -------------------------
# Rebuild en Jenkins
# -------------------------
async def rebuild_in_jenkins(browser, num, suffix, url):
    from Deployment_Defect import jenkins_login   # login clásico de Jenkins

    label = env_label(num, suffix)
    target = rebuild_target(url)
    user, password = get_credentials("jenkins", default_username=tlc_config.JENKINS_DEFAULT_USER)

    context = await browser.new_context(viewport=None)
    try:
        page = await context.new_page()
        print(f"🔨 Rebuild {label} → {target}")
        await page.goto(target, timeout=180000)
        await page.wait_for_load_state("domcontentloaded")
        await jenkins_login(page, user, password)
        if "/job/" not in page.url:
            await page.goto(target, timeout=180000)

        await page.locator('a:has-text("Rebuild")').first.click()
        await page.wait_for_load_state("networkidle")
        await page.get_by_role("button", name="Rebuild").click()
        await page.wait_for_load_state("domcontentloaded")
        print(f"🚀 Rebuild disparado para {label}")
        await asyncio.sleep(3)
        return True
    except Exception as exc:
        print(f"❌ No pude hacer el rebuild de {label}: {exc}")
        print(f"   Hazlo a mano: {target}")
        return False
    finally:
        await context.close()


# -------------------------
# MAIN
# -------------------------
async def main_async(targets, do_rebuild):
    results = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            args=[
                "--start-maximized",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--disable-features=CalculateNativeWinOcclusion",
            ],
        )
        try:
            context = await browser.new_context(
                viewport=None,
                http_credentials={"username": e2e.ATP_USERNAME, "password": e2e.ATP_PASSWORD},
            )
            # SAML una sola vez; las demás tabs ya entran logueadas.
            login_page = await e2e.ensure_logged_in(context)
            try:
                await login_page.close()
            except Exception:
                pass

            for num, suffix, url in targets:
                label = env_label(num, suffix)
                print(f"\n{'=' * 60}\n🧹 {label}: liberando espacio (EAST y WEST)\n{'=' * 60}")

                outcomes = await asyncio.gather(*(
                    run_tenant(context, num, suffix, tenant, i * STAGGER_SECONDS, f"[{label} {tenant[0]}]")
                    for i, tenant in enumerate(TENANTS)
                ))
                cleaned = all(outcomes)
                results[label] = cleaned

                if not cleaned:
                    print(f"⚠️ {label}: la limpieza no terminó bien; NO hago rebuild.")
                    continue
                if not do_rebuild:
                    continue

                job_url = url or find_job_url_in_daily(num, suffix)
                if not job_url:
                    print(f"⚠️ {label}: no sé qué build rebuildear (pásalo como {num}{suffix}=<link>).")
                    continue
                await rebuild_in_jenkins(browser, num, suffix, job_url)
        finally:
            await browser.close()

    print("\n🏁 Resumen")
    for label, ok in results.items():
        print(f"   {'✅' if ok else '❌'} {label}")
    return 0 if results and all(results.values()) else 1


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    do_rebuild = "--no-rebuild" not in sys.argv[1:]

    if not args:
        raw = input("\n🧩 Env(s) a limpiar (e.g. 67qa, 12qa): ").strip()
        args = [x for x in re.split(r"[,\s]+", raw) if x]

    targets = parse_targets(args)
    if not targets:
        print("❌ No envs provided.")
        return 1

    return asyncio.run(main_async(targets, do_rebuild))


if __name__ == "__main__":
    sys.exit(main())
