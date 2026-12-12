from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
import json
import os
import re
import subprocess
import time
from collections import OrderedDict
import sys

ENV_MAP = {
    "UAT1": "infgca7",
    "UAT2": "infgca5",
    "UAT3": "infgca1",
    "NC2": "infgba3",
    "B2B": "infgca3",
}

AUTO_FOLDERS = {"UAT1": "alex", "UAT2": "Alex"}

MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

MAX_CYCLES = 120
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
BACK_WORDS = {"back", "b", "<", "atras", "atrás", "regresar"}

MOBILEPASS_EXE = r"C:\Program Files (x86)\SafeNet\Authentication\MobilePASS\MobilePASS.exe"
CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
CITRIX_URL = "https://ctx.example.com/Citrix/CsdeWeb/"
OUT_PATH = r"C:\Users\you\Documents\BLX JF\Notes\Ultimate_Billing.txt"

AUTO = "auto"
CLICK_FLAG = "--click-citrix-continue"


class BackSignal(Exception):
    pass


class QuitSignal(Exception):
    pass


# ------------------------------------------------------------------ input helpers

def ask(prompt="", default=None):
    """Read one line. 'back' goes to the previous question; a blank answer returns `default` if given."""
    try:
        text = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        raise QuitSignal
    if text.lower() in BACK_WORDS:
        raise BackSignal
    if not text and default is not None:
        return default
    return text


def more_input_pending():
    """True if the user is still pasting (more characters waiting in the console buffer)."""
    try:
        import msvcrt
    except ImportError:
        return False
    time.sleep(0.2)
    return msvcrt.kbhit()


def read_block(allow_keep=False):
    """
    Read pasted lines. Blank lines inside a paste are skipped; a blank line typed by hand
    finishes the block. Returns the list of non-blank lines, or None to keep the current value.
    """
    collected = []
    while True:
        line = ask()
        if line:
            collected.append(line)
            continue
        if more_input_pending():
            continue
        if collected:
            return collected
        if allow_keep:
            return None


def hint(current):
    return f" [{current}]" if current else ""


# ------------------------------------------------------------------ parsing helpers

def parse_date(date_str):
    """Parse YYYYMMDD, DD-MMM-YY, DD-MMM-YYYY or YYYY-MM-DD (extra text after the date is ignored)."""
    tokens = date_str.strip().split()
    if not tokens:
        raise ValueError("Empty date")
    token = tokens[0]

    if token.isdigit():
        if len(token) == 8:
            try:
                return datetime.strptime(token, "%Y%m%d")
            except ValueError:
                pass
    else:
        for fmt in ("%d-%b-%y", "%d-%b-%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(token, fmt)
            except ValueError:
                continue

    raise ValueError(f"Invalid date: '{token}' (use YYYYMMDD or DD-MMM-YY)")


def nbd_from_month(text, day):
    """'dec 2026' + cycle day -> date. None if there is no cycle day or the text is not 'MONTH YEAR'."""
    m = re.fullmatch(r"([a-z]+)\s+(\d{2}|20\d\d)", text.strip().lower())
    if not day or not m or m.group(1) not in MONTH_MAP:
        return None
    year = int(m.group(2))
    return datetime(year + 2000 if year < 100 else year, MONTH_MAP[m.group(1)], day)


def parse_month_year_or_count(input_str):
    """A number (billing cycles) or 'MONTH YEAR' (e.g. 'feb 2026')."""
    input_str = input_str.strip().lower()

    if input_str.isdigit():
        count = int(input_str)
        if count < 1:
            raise ValueError("Number of billings must be at least 1")
        if count > MAX_CYCLES:
            raise ValueError(f"Too many billing cycles (max {MAX_CYCLES})")
        return {'mode': 'count', 'value': count}

    parts = input_str.split()
    if len(parts) == 1 and parts[0] in MONTH_MAP:  # year comes from the NBD
        return {'mode': 'month_year', 'month': MONTH_MAP[parts[0]], 'year': None}
    if len(parts) != 2:
        raise ValueError("Format should be: NUMBER (e.g., '3') OR 'MONTH YEAR' (e.g., 'feb 2026')")

    month_str, year_str = parts
    if month_str not in MONTH_MAP:
        raise ValueError(f"Invalid month: {month_str}")
    if not year_str.isdigit():
        raise ValueError(f"Invalid year: {year_str}")

    year = int(year_str)
    if year < 100:
        year += 2000
    if not 2000 <= year <= 2100:
        raise ValueError(f"Invalid year: {year_str}")

    return {'mode': 'month_year', 'month': MONTH_MAP[month_str], 'year': year}


LIST_PREFIX = re.compile(r"^\s*(?:\d{1,3}[.)]|[-*•])\s+")
def extract_accounts(line):
    """
    Billing accounts (BA) in one pasted line, whatever the format around them.
    BAs have 9-10 digits; customer ids (CA, 8 digits) are never taken.
    """
    return re.findall(r"(?<![\w.])\d{9,10}(?!\w)", LIST_PREFIX.sub("", line))


def in_list(accounts):
    return [f"'{acc}'," if i < len(accounts) - 1 else f"'{acc}'" for i, acc in enumerate(accounts)]


# ------------------------------------------------------------------ side actions

def copy_to_clipboard(text):
    try:
        subprocess.run(["clip"], input=text, text=True, check=True)
        print("📋 First SQL copied to clipboard.")
    except Exception as e:
        print(f"⚠️ Could not copy first SQL to clipboard: {e}")


def open_mobilepass_and_citrix():
    try:
        subprocess.Popen([MOBILEPASS_EXE])
        subprocess.Popen([CHROME_EXE, CITRIX_URL])
        # Separate process so the ticket prompt is not blocked while the page loads.
        subprocess.Popen([sys.executable, os.path.abspath(__file__), CLICK_FLAG],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("🔐 MobilePASS and Citrix opened.")
        save_daily(apps_opened=True)
    except Exception as e:
        print(f"⚠️ Could not open MobilePASS/Citrix: {e}")


def click_citrix_continue(timeout=90):
    """Click 'Continue' on the Citrix 'AUTHORIZED ACCESS ONLY' notice in Chrome (and nowhere else)."""
    from pywinauto import Desktop

    deadline = time.time() + timeout
    while time.time() < deadline:
        for window in Desktop(backend="uia").windows(class_name="Chrome_WidgetWin_1"):
            try:
                elements = window.descendants()
                if not any("AUTHORIZED ACCESS ONLY" in e.element_info.name for e in elements):
                    continue
                for e in elements:
                    if e.element_info.name.strip() == "Continue" and e.element_info.control_type in ("Hyperlink", "Button"):
                        e.invoke()
                        return True
            except Exception:
                continue  # page still loading or window closed
        time.sleep(1)
    return False


def daily_state_path():
    return os.path.join(os.path.dirname(OUT_PATH), "blx_billing_daily.json")


def load_daily():
    """What already happened today: {'date', 'runs': {env: n}, 'apps_opened'}. Resets every day."""
    today = datetime.today().strftime("%Y%m%d")
    try:
        with open(daily_state_path(), encoding="utf-8") as f:
            data = json.load(f)
        if data.get("date") == today:
            if not isinstance(data.get("runs"), dict):
                data["runs"] = {}
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {"date": today, "runs": {}, "apps_opened": False}


def save_daily(**changes):
    data = dict(load_daily(), **changes)
    try:
        os.makedirs(os.path.dirname(daily_state_path()), exist_ok=True)
        with open(daily_state_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError as e:
        print(f"⚠️ Could not save today's run counter: {e}")


def ask_run_number(env):
    """Number for the _00N suffix (per environment, starts at 1); Enter accepts, or type another one."""
    suggested = max(load_daily()["runs"].get(env, 0), 0) + 1
    if suggested == 1:
        return 1
    while True:
        raw = ask(f"\nThis is {env} run #{suggested} of today (_{suggested:03d}). Enter = ok, or type the right number: ",
                  default=str(suggested))
        if raw.isdigit() and 1 <= int(raw) <= 999:
            return int(raw)
        print("❌ Type a number between 1 and 999.")


def load_credentials():
    try:
        # La contraseña del servidor sale del almacén cifrado (py TLC\Setup_Credentials.py blx_unix).
        sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "TLC"))
        from nc_credentials import get_credentials
        return get_credentials("blx_unix", default_username="you")
    except Exception as e:
        print(f"⚠️ Could not load the saved server credentials ({e}).")
        print("   The output will show <USER> / <PASSWORD> placeholders instead.\n")
        return "<USER>", "<PASSWORD>"


# ------------------------------------------------------------------ ticket parsing

ENV_PATTERN = r"\b(UAT\s?[123]|NC2|B2B)\b"


MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)")
VERSION_LINE = re.compile(r"version|labels|\b\d{2}\.\d{2}\b", re.IGNORECASE)

NUMBER_WORDS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), start=1)}
NUM = r"(?:\d{1,3}|" + "|".join(NUMBER_WORDS) + r")"
UNIT = r"(?:months?|(?:bill(?:ing)?\s+)?cycles|(?:bill(?:ing)?\s+)?cycle(?!\s*\d)|bill\s*runs?)"
COUNT_RE = re.compile(rf"\b({NUM})\s*(?:\(\d+\)\s*)?(?:(?:full|more|additional|consecutive)\s+)?{UNIT}\b", re.IGNORECASE)
RANGE_RE = re.compile(rf"\b{NUM}\s*(?:-|to|or|and)\s*{NUM}\s+{UNIT}\b", re.IGNORECASE)
MONTH_NAMES = "|".join(sorted(list(MONTH_MAP) + ["sept"], key=len, reverse=True))
UNTIL_RE = re.compile(
    rf"\b(?:current(?:\s+(?:to|through|thru))?|through|thru|until|till|up\s*to|bill(?:ed)?\s+to|to)\s+"
    rf"(?:the\s+)?(?:end\s+of\s+)?({MONTH_NAMES})\b\.?(?:\s*\d{{1,2}}(?:st|nd|rd|th)?\b)?"
    rf"(?:\s*,?\s*(?:of\s+)?(20\d\d)\b)?",
    re.IGNORECASE,
)
# Words that suggest a duration/date we did not fully understand -> ask instead of guessing.
DOUBT_RE = re.compile(
    r"\b(?:months?|cycles|through|thru|until|till|up\s*to|current|twice|thrice|quarters?|years?|weeks?|"
    r"january|february|march|april|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|20\d\d)\b|\b\d{1,2}/\d{1,2}\b",
    re.IGNORECASE,
)


def parse_cycles(lines):
    """
    Returns (value, evidence). value is '3' / 'nov 2026', '1' when the ticket says nothing
    about duration, or None when it is unclear and the user must answer.
    """
    text = " ".join(line for line in lines if not VERSION_LINE.search(line))
    text = re.sub(r"\s+", " ", text)
    values, evidence, unclear = set(), [], bool(RANGE_RE.search(text))

    def snippet(m):
        return "..." + text[max(0, m.start() - 30):m.end() + 20].strip() + "..."

    for m in COUNT_RE.finditer(text):
        word = m.group(1).lower()
        values.add(str(NUMBER_WORDS.get(word) or int(word)))
        evidence.append(snippet(m))
    for m in UNTIL_RE.finditer(text):
        evidence.append(snippet(m))
        if m.group(2):
            word = m.group(1).lower()
            month = MONTH_MAP["sep" if word == "sept" else word]
            name = datetime(2000, month, 1).strftime("%b").lower()
            values.add(f"{name} {m.group(2)}")
        else:
            word = m.group(1).lower()
            month = MONTH_MAP["sep" if word == "sept" else word]
            values.add(datetime(2000, month, 1).strftime("%b").lower())

    leftover = UNTIL_RE.sub(" ", COUNT_RE.sub(" ", text))
    doubt = DOUBT_RE.search(leftover)
    if doubt:
        unclear = True
        evidence.append("..." + leftover[max(0, doubt.start() - 30):doubt.end() + 20].strip() + "...")

    # "to Dec" and "to Dec 2026" in the same ticket are the same target
    values -= {v.split()[0] for v in values if " " in v}
    evidence = list(dict.fromkeys(evidence))

    if unclear or len(values) > 1:
        return None, evidence
    if values:
        value = values.pop()
        try:
            parse_month_year_or_count(value)
        except ValueError:
            return None, evidence
        return value, evidence
    return "1", []


def ticket_accounts(lines):
    return list(OrderedDict.fromkeys(number for line in lines for number in extract_accounts(line)))


def parse_ticket(raw_lines):
    """Pull environment, ticket number, accounts and billing cycles out of a pasted Jira ticket."""
    found = {}
    lines = [re.sub(r"https?://\S+", "", MARKDOWN_LINK.sub(r"\1", line)).strip() for line in raw_lines]
    # Drop only the neighbour-ticket fragment; the real key can share that line in a plain-text paste.
    lines = [re.sub(r"(previous|next)\s+issue\W*(BLP-\d+)?\W?", " ", line, flags=re.IGNORECASE).strip()
             for line in lines]

    # Ticket: whatever follows "BLP-", even if glued to the previous word ("ProdBLP-34961").
    mentions = re.findall(r"BLP-(\d+)", "\n".join(lines), re.IGNORECASE)
    keys = set(mentions)
    if len(keys) > 1:
        alone = {m.group(1) for line in lines
                 if (m := re.fullmatch(r"BLP-(\d+)", LIST_PREFIX.sub("", line), re.IGNORECASE))}
        keys = alone or keys
    if len(keys) == 1:
        found["ticket"] = keys.pop()

    # Environment: a line starting with it wins; version lines are only a fallback.
    body = [line for line in lines if not VERSION_LINE.search(line)]
    envs = [m.group(1) for line in body if (m := re.match(ENV_PATTERN, line, re.IGNORECASE))]
    if not envs:
        envs = re.findall(ENV_PATTERN, "\n".join(body), re.IGNORECASE)
    if not envs:  # only "Affects Version: 26.12 UAT1 Prod" mentions it
        envs = re.findall(ENV_PATTERN, "\n".join(lines), re.IGNORECASE)
    unique = {re.sub(r"\s", "", e).upper() for e in envs}
    if len(unique) == 1:
        found["env"] = unique.pop()

    accounts = ticket_accounts(lines)
    if accounts:
        found["accounts"] = accounts

    if found:
        found["cycles"], found["cycles_evidence"] = parse_cycles(lines)

        # "cycle 20" = day of the month of the NBD; ignored if the ticket gives two different days.
        days = {int(d) for d in re.findall(r"\bcycle\s*[#:]?\s*(\d{1,2})\b(?!\s*(?:months?|cycles))",
                                            "\n".join(body), re.IGNORECASE)}
        if len(days) == 1 and 1 <= min(days) <= 31:
            found["cycle_day"] = days.pop()

    return found


def save_pasted_ticket(lines):
    """Keep the last paste so a missed detection can be diagnosed."""
    try:
        with open(os.path.join(os.path.dirname(OUT_PATH), "last_ticket_paste.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except OSError:
        pass


# ------------------------------------------------------------------ wizard steps

def step_paste_ticket(state):
    print("Paste the whole ticket, then an empty line (or just Enter to answer one by one):")
    while True:
        lines = read_block(allow_keep=True)
        if lines is None:
            state["from_ticket"] = set()
            return

        save_pasted_ticket(lines)
        found = parse_ticket(lines)
        if not found:
            print("❌ I couldn't find anything useful there. Paste again, or just Enter to answer one by one.")
            continue

        print("\nFound in the ticket:")
        print(f"   Environment: {found.get('env', '?? (will ask)')}")
        print(f"   Ticket:      {found.get('ticket', '?? (will ask)')}")
        print(f"   Accounts:    {', '.join(found.get('accounts', [])) or '?? (will ask)'}")

        cycles, evidence = found.pop("cycles"), found.pop("cycles_evidence")
        if cycles is None:
            print("   Bill until:  ?? NOT CLEAR (will ask)")
        elif evidence:
            note = " (first one from the NBD on)" if cycles in MONTH_MAP else ""
            print(f"   Bill until:  {cycles}{note}")
        else:
            print("   Bill until:  1 billing run (the ticket doesn't say)")
        for text in evidence:
            print(f"                ticket says: \"{text}\"")

        if "cycle_day" in found:
            print(f"   NBD day:     {found['cycle_day']} (cycle {found['cycle_day']})")

        while True:
            answer = ask("Correct?(Enter = yes, n = review one by one, back = paste again): ").lower()
            if answer in ("", "y", "yes", "n", "no"):
                break
            print("❌ Press Enter, or type n or back.")

        for key in ("env", "ticket", "accounts", "billing_config", "cycles_text", "cycle_day"):
            state.pop(key, None)
        state.update(found)
        detected = set(found)
        if cycles is not None:
            state["cycles_text"] = cycles
            state["billing_config"] = parse_month_year_or_count(cycles)
            detected.add("cycles")
        state["from_ticket"] = set() if answer in ("n", "no") else detected
        return


def step_env(state):
    if "env" in state.get("from_ticket", ()):
        return AUTO

    current = state.get("env")
    while True:
        print("Environments: UAT1, UAT2, UAT3, NC2, B2B")
        raw = ask(f"Environment{hint(current)}: ", default=current)
        choice = re.sub(r"[\s_-]+", "", raw).upper()
        if choice in ENV_MAP:
            state["env"] = choice
            return
        print("❌ Invalid environment. Try again.\n")


def step_folder(state):
    env = state["env"]
    if env in AUTO_FOLDERS:
        state["folder"] = AUTO_FOLDERS[env]
        print(f"Folder: {state['folder']} (auto for {env})")
        return AUTO

    current = state.get("folder_manual")
    while True:
        raw = ask(f"Folder (e.g. Alex){hint(current)}: ", default=current)
        if SAFE_NAME.match(raw):
            state["folder"] = state["folder_manual"] = raw
            return
        print("❌ Folder can only have letters, numbers, '-', '_' or '.'. Try again.")


def step_ticket(state):
    if "ticket" in state.get("from_ticket", ()):
        return AUTO

    current = state.get("ticket")
    while True:
        raw = ask(f"Ticket number (e.g. 16540){hint(current)}: ", default=current)
        if SAFE_NAME.match(raw):
            state["ticket"] = raw
            return
        print("❌ Ticket can only have letters, numbers, '-', '_' or '.'. Try again.")


def step_accounts(state):
    if "accounts" in state.get("from_ticket", ()):
        return AUTO

    current = state.get("accounts")
    print("\nPaste the accounts (any format: plain list, 'BAID ...' blocks, email text...).")
    if current:
        print(f"Finish with an empty line (empty right away = keep the current {len(current)} accounts).")
    else:
        print("Finish with an empty line:")

    while True:
        lines = read_block(allow_keep=bool(current))
        if lines is None:
            return

        accounts, ignored = [], []
        for line in lines:
            found = extract_accounts(line)
            if found:
                accounts.extend(found)
            else:
                ignored.append(line)

        accounts = list(OrderedDict.fromkeys(accounts))
        if not accounts:
            print("❌ I couldn't find any account number in that. Paste again (or 'back').")
            continue

        suspicious = [t for t in ignored if re.search(r"\d", t)]
        if suspicious:
            print(f"\nℹ️ Ignored {len(suspicious)} line(s) that have digits but no account number:")
            for text in suspicious:
                print(f"   - {text[:70]}")
        print(f"✅ {len(accounts)} account(s) detected: {', '.join(accounts)}")
        state["accounts"] = accounts
        return


def step_sql(state):
    accounts = state["accounts"]
    first_sql = "\n".join(
        ["SELECT * FROM account WHERE account_num in ("] + in_list(accounts) + [") order by NEXT_BILL_DTM asc;"]
    )
    print("\nRun this SQL to check NBDs:\n")
    print(first_sql)
    print("")
    copy_to_clipboard(first_sql)
    return AUTO


def step_multiple(state):
    if len(state["accounts"]) == 1:
        state["multiple"] = 'n'
        return AUTO

    current = state.get("multiple")
    while True:
        raw = ask(f"Are there multiple NBDs? (y/n){hint(current)}: ", default=current).lower()
        if raw in ("y", "yes", "s", "si", "sí"):
            state["multiple"] = 'y'
            return
        if raw in ("n", "no"):
            state["multiple"] = 'n'
            return
        print("❌ Please answer y or n.")


def step_nbd(state):
    accounts = state["accounts"]

    if state["multiple"] == 'y':
        existing = state.get("account_dates") if state.get("nbd_mode") == 'y' else None
        keep_ok = bool(existing) and set(existing) == set(accounts)

        print("\nPaste each account with its date (format: ACCOUNT_NUM DATE)")
        print("Date can be YYYYMMDD or DD-MMM-YY (e.g., 1100353036 20251101 or 1100353036 01-NOV-25)")
        print("Finish with an empty line" + (" (empty right away = keep the current dates):" if keep_ok else ":"))

        while True:
            lines = read_block(allow_keep=keep_ok)
            if lines is None:
                return

            account_dates = OrderedDict()
            errors = []
            for line in lines:
                parts = [p for p in re.split(r"[\s,;]+", LIST_PREFIX.sub("", line).strip()) if p]
                if len(parts) < 2:
                    errors.append(f"{line[:60]}  ->  expected: ACCOUNT_NUM DATE")
                    continue
                try:
                    account_dates[parts[0]] = parse_date(parts[1])
                except ValueError as e:
                    errors.append(f"{line[:60]}  ->  {e}")

            if errors:
                print("❌ These lines didn't work:")
                for err in errors:
                    print(f"   - {err}")
                print("Paste everything again (or 'back').")
                continue

            missing = [a for a in accounts if a not in account_dates]
            if missing:
                print(f"⚠️ No date given for: {', '.join(missing)} (they will be left out; use 'back' to redo).")

            state["account_dates"] = account_dates
            state["accounts"] = list(account_dates.keys())
            state["nbd_mode"] = 'y'
            return

    current = state.get("nbd_text")
    day = state.get("cycle_day")
    while True:
        if day:
            print(f"\nTicket says cycle {day}, so the NBD is day {day}.")
            raw = ask(f"NBD month (e.g. 'dec 2026') or full date{hint(current)}: ", default=current)
        else:
            raw = ask(f"\nEnter NBD (YYYYMMDD or DD-MMM-YY){hint(current)}: ", default=current)
        try:
            nbd = nbd_from_month(raw, day) or parse_date(raw)
        except ValueError as e:
            print(f"❌ {e}")
            continue
        if day and nbd.day != day:
            if ask(f"⚠️ That date is day {nbd.day} but the ticket says cycle {day}. Use it anyway? (y/n): ").lower() != "y":
                continue
        if day:
            print(f"NBD: {nbd.strftime('%Y%m%d')}")
        state["nbd_text"] = raw
        state["account_dates"] = OrderedDict((acc, nbd) for acc in accounts)
        state["nbd_mode"] = 'n'
        return


def step_cycles(state):
    if "cycles" in state.get("from_ticket", ()):
        print(f"Billing cycles: {state['cycles_text']} (from ticket)")
        return AUTO

    current = state.get("cycles_text")
    while True:
        print("\nHow many billing cycles to generate?")
        print("  - Enter a NUMBER (e.g., 1, 2, 3) for that many billing cycles")
        print("  - OR enter MONTH YEAR (e.g., 'dec 2026', 'feb 2027') to bill until that month")
        raw = ask(f"Your choice{hint(current)}: ", default=current)
        try:
            state["billing_config"] = parse_month_year_or_count(raw)
        except ValueError as e:
            print(f"❌ {e}")
            continue
        state["cycles_text"] = raw
        return


def step_generate(state):
    try:
        generate(state)
    except (BackSignal, QuitSignal):
        raise
    except Exception as e:
        print(f"\n❌ Could not generate the output: {e}")
        print("Going back so you can fix your answers.\n")
        raise BackSignal


STEPS = [step_paste_ticket, step_env,step_folder, step_ticket, step_accounts, step_sql,
         step_multiple, step_nbd, step_cycles, step_generate]


def run_wizard(state):
    idx = 0
    auto = set()
    failures = 0
    while idx < len(STEPS):
        try:
            result = STEPS[idx](state)
        except BackSignal:
            failures = 0
            prev = idx - 1
            while prev >= 0 and prev in auto:
                prev -= 1
            if prev < 0:
                print("↩️ That's the first question, nothing to go back to.")
            else:
                print("↩️ Going back...\n")
                idx = prev
            continue
        except QuitSignal:
            raise
        except Exception as e:
            failures += 1
            print(f"⚠️ Something went wrong in this step: {e}")
            if failures >= 3:
                print("❌ Same error 3 times in a row, stopping.")
                raise QuitSignal
            print("Let's try that question again.\n")
            continue

        failures = 0
        if result == AUTO:
            auto.add(idx)
        else:
            auto.discard(idx)
        idx += 1


# ------------------------------------------------------------------ output generation

def generate(state):
    infgca = ENV_MAP[state["env"]]
    folder = state["folder"]
    ticket = state["ticket"]
    accounts = state["accounts"]
    account_dates = state["account_dates"]
    multiple_nbds = state["multiple"]
    billing_config = state["billing_config"]
    UNIX_USER = state["unix_user"]
    UNIX_PASSWORD = state["unix_password"]

    today_str = datetime.today().strftime("%Y%m%d")

    if billing_config['mode'] == 'month_year' and billing_config['year'] is None:
        # first such month on or after the earliest NBD
        first = min(account_dates.values())
        year = first.year + (1 if billing_config['month'] < first.month else 0)
        billing_config = dict(billing_config, year=year)
        print(f"\nBilling through {datetime(year, billing_config['month'], 1):%b %Y}")

    # Generate all unique billing dates for all accounts
    all_bill_dates = set()
    account_bill_dates = {}  # {account_num: [date1, date2, ...]}

    for account, nbd_date in account_dates.items():
        bill_dates = []
        current_date = nbd_date
        billing_count = 0

        while True:
            bill_dates.append(current_date)
            all_bill_dates.add(current_date)
            billing_count += 1

            if billing_config['mode'] == 'count':
                if billing_count >= billing_config['value']:
                    break
            else:  # mode == 'month_year'
                end_month = billing_config['month']
                end_year = billing_config['year']
                if current_date.year > end_year or (current_date.year == end_year and current_date.month >= end_month):
                    break

            current_date = current_date + relativedelta(months=1)

        account_bill_dates[account] = bill_dates

    sorted_bill_dates = sorted(all_bill_dates)

    last_bd = sorted_bill_dates[-1]
    last_bd_str = last_bd.strftime("%Y%m%d")
    next_bd = (last_bd + timedelta(days=1)).strftime("%Y%m%d")

    # Group accounts by their INITIAL billing date (NBD) to process them together
    nbd_groups = OrderedDict()  # {nbd_date: [accounts]}
    for account, nbd_date in account_dates.items():
        nbd_groups.setdefault(nbd_date, []).append(account)

    accounts_csv = ", ".join(accounts)
    base_path = f"/home/{infgca}/{folder}/{ticket}"

    run_number = ask_run_number(state["env"])
    lines = []

    def o(s=""):
        print(s)
        lines.append(s)

    # ================= OUTPUT =================
    o("0) Data for the whole process")
    o(base_path)
    o(f"ACCS: {accounts_csv}")
    o(f"Today's date: {today_str}")

    if multiple_nbds == 'y':
        nbds_str = ", ".join([d.strftime("%Y%m%d") for d in sorted_bill_dates])
        o(f"NBDs: {nbds_str}")
    else:
        o(f"NBD: {list(account_dates.values())[0].strftime('%Y%m%d')}")

    o(f"Last BD: {last_bd_str}")
    o(f"Last BD +1: {next_bd}")
    o("")
    o("-------------Actual Process (Bill Cycle Date)------------------------------")
    o("1) Query")
    o("select * from GPARAMS where name='SYSdateOverride';")
    o("")
    o("if not:")
    o("insert into GPARAMS (name, \"TYPE\", start_dtm, string_value, integer_value) values('SYSdateOverride' ,'STRING',date '1990-01-01','ANY',null);")
    o("COMMIT")
    o("")
    o("2) Billing account (SQL)")
    o("SELECT * FROM account WHERE account_num in (")
    for item in in_list(accounts):
        o(item)
    o(") order by NEXT_BILL_DTM asc;")
    o("")
    o("3) Login (PUTTY):")
    o(UNIX_USER)
    o(UNIX_PASSWORD)
    o(f"dzdo -iu {infgca}")
    o(UNIX_PASSWORD)
    o("")
    o("4) Folder creation & Today's date for IREP:")
    o(f"cd {folder}")
    o(f"mkdir {ticket}")
    o("chmod 777 *")
    o(f"cd {ticket}")
    o(f"export GENEVA_FIXEDDATE='{today_str} 00000000'")
    o("IREP")
    o("")
    o("5) Billing")

    # Generate billing commands grouped by NBD group
    bg_log_counter = 1

    for nbd_date in sorted(nbd_groups.keys()):
        accts_in_group = nbd_groups[nbd_date]

        current_date = nbd_date
        group_dates = []
        billing_count = 0

        while True:
            group_dates.append(current_date)
            billing_count += 1

            if billing_config['mode'] == 'count':
                if billing_count >= billing_config['value']:
                    break
            else:  # mode == 'month_year'
                end_month = billing_config['month']
                end_year = billing_config['year']
                if current_date.year > end_year or (current_date.year == end_year and current_date.month >= end_month):
                    break

            current_date = current_date + relativedelta(months=1)

        for date in group_dates:
            date_str = date.strftime("%Y%m%d")
            bg_args = " ".join(f"-a {a}" for a in accts_in_group)

            o(f"export GENEVA_FIXEDDATE='{date_str} 00000000'")
            o(f'BG -a "{bg_args}" >>BGLog{bg_log_counter if bg_log_counter > 1 else ""}')

            bg_log_counter += 1

        o("chmod 777 *")
        o("")

    o("6) .xml Creation + BDW, MFM & Language")
    o("ING >>ING")
    o("BDW -a \"-formatterID 2 -bill\">>BDW")
    o("BDW -m COMPLETE -a \"-bill -formatterID 2\">>BDW2")
    o("MFM -a \"-plugInPath $INFINYS_ROOT/RB/lib/libGnvJIBP.so\">>MFM")
    o("export NLS_LANG=AMERICAN_AMERICA.AL32UTF8")
    o("BLXMFE >> BLXMFE.log")
    o("export NLS_LANG=AMERICAN_AMERICA.WE8MSWIN1252")
    o("chmod 777 *")
    o(f"cd /t3appdata/{infgca}/RBInterface/Data/BLXMFE/Invoices//BILLDATA/THRESHOLD/")
    o("")
    o("7) Copying files to folder:")
    o(f"REPLACE THIS MANUALLY: {today_str}_{run_number:03d}")
    o(f"cp BLXTelco_THRESHOLD_{today_str}_{run_number:03d}.xml {base_path}")
    o(f"cp PROCESS.JOB {base_path}")
    o(f"cd {base_path}")
    o("chmod 777 *")
    o("")
    o("tail -n 1 PROCESS.JOB > PROCESS.tmp && mv PROCESS.tmp PROCESS.JOB && sed -i 's/_THRESHOLD_/_THRESHOLD_TEST_/g; s/PROC=PDFOnly2/PROC=UATPDFONLY/g' PROCESS.JOB")
    o(f"mv BLXTelco_THRESHOLD_{today_str}_{run_number:03d}.xml BLXTelco_THRESHOLD_TEST_{today_str}_{run_number:03d}.xml")
    o(f"zip BLXTelco_THRESHOLD_TEST_{today_str}_{run_number:03d}.zip BLXTelco_THRESHOLD_TEST_{today_str}_{run_number:03d}.xml PROCESS.JOB")
    o("chmod 777 *")
    o("")
    o("--------------------------------------------------------------------------------------------------------")
    o("")
    o("Want to do Journaling?")
    o("1) Here:")
    o("cat > a.txt")
    for acc in accounts:
        o(acc)
    o("")
    o("Ctrl D")
    o("")
    o(f"export GENEVA_FIXEDDATE='{next_bd} 00000000'")
    o(f'FDE -m INITIALISE -a "-extractMode 1 -extractDat {last_bd_str}">>FDE_Actual_I01.log')
    o(f'nohup FDE -m WORK -a "-extractMode 1 -extractDat {last_bd_str} -acctsFile a.txt">> FDE_Actual_W.log 2>&1 &')
    o("")
    o(f'FDE -m COMPLETE -a "-extractMode 1 -extractDat {last_bd_str}">>FDE_Actual_C.log')
    o("chmod 777 *")

    for d in sorted_bill_dates:
        o(f'IREP -a "-revenueMode ACTUAL -billDtm {d.strftime("%Y%m%d")}"')

    o(f'FDE -m INITIALISE -a "-extractMode 4 -extractDat {last_bd_str}" >>FDE_IREP_I')
    o(f'FDE -m WORK -a "-extractMode 4 -extractDat {last_bd_str} -acctsFile a.txt" >>FDE_IREP_W')
    o("")
    o(f'FDE -m COMPLETE -a "-extractMode 4 -extractDat {last_bd_str}" >> FDE_IREP_C')
    o('nohup GLIFACE -a "-revenueMode ACTUAL -mode NORMAL">> GLIFACE_ACTUAL3.log 2>&1 &')
    o("chmod 777 *")
    o("")

    # Generate RRDEP commands - grouped by date
    counter = 1
    extract_counter = 1

    for bill_date in sorted_bill_dates:
        date_str = bill_date.strftime("%Y%m%d")

        accts_for_date = [account for account, dates in account_bill_dates.items() if bill_date in dates]

        for acc in accts_for_date:
            o(f'RRDEP -a "-m Normal -type Revenue -extractDate {date_str} -accountNum {acc}" >ACT_N{counter}')
            counter += 1

        o(f'RRDEP -a "-m Extract -type Revenue -extractDate {date_str}" >>ACT_E{extract_counter:02d}')
        o(f'RRDEP -a "-m Extract -type BillEvent -extractDate {date_str}" >>RRDEP_BE{extract_counter:02d}')
        o("chmod 777 *")
        o("")

        extract_counter += 1

    o("REMEMBER TO TAKE FILES NOW!!")
    o(f"find /t3appdata/{infgca}/RBInterface/Data/RRDEP/RRFiles/ -name 'NC1*' -mmin -10 | zip -j {base_path}/RevRec_Files.zip -@")
    o(f"find /t3appdata/{infgca}/RBInterface/Data/GLIFACE/Feed_files/processed -name 'NC1*' -mmin -10 | zip -j {base_path}/Oracle_Files.zip -@")
    o("chmod 777 *")
    o("")
    o("WinSCP paths:")
    o(f"/t3appdata/{infgca}/RBInterface/Data/RRDEP/RRFiles/")
    o(f"/t3appdata/{infgca}/RBInterface/Data/GLIFACE/Feed_files/processed")
    o("")
    o("if manual:")
    o(f"cd /t3appdata/{infgca}/RBInterface/Data/GLIFACE/Feed_files/processed")
    o("chmod 777 *")
    o(f"cd /t3appdata/{infgca}/RBInterface/Data/RRDEP/RRFiles/")
    o("chmod 777 *")
    o(f"cd {base_path}")
    o("chmod 777 *")
    o("")
    o(f'FDE -m INITIALISE -a "-extractMode 8 -extractDat {last_bd_str}" >>FDE_RRACT_I')
    o(f'FDE -m WORK -a "-extractMode 8 -extractDat {last_bd_str} -acctsFile a.txt" >>FDE_RRACT_W')
    o("")
    o(f'FDE -m COMPLETE -a "-extractMode 8 -extractDat {last_bd_str}" >> FDE_RRACT_C')
    o('nohup GLIFACE -a "-revenueMode ACTUAL -mode NORMAL">> GLIFACE_ACTUAL4.log 2>&1 &')
    o("chmod 777 *")
    o("")
    o("Refresh WINSCP & Take New Files:")
    o("")
    o(f"find /t3appdata/{infgca}/RBInterface/Data/GLIFACE/Feed_files/processed -name 'NC1*' -mmin -5 | zip -j Offset_Files.zip -@")
    o("chmod 777 *")
    o("")
    o("if manual:")
    o(f"cd /t3appdata/{infgca}/RBInterface/Data/GLIFACE/Feed_files/processed")
    o("chmod 777 *")
    o(f"cd {base_path}")
    o("chmod 777 *")
    o("")
    o("FINACCTJOURNAL export:")
    o("select * from finacctjournal where account_num in (")
    for item in in_list(accounts):
        o(item)
    o(") and fde_extract_id in ('4400', '4401','4402');")
    o("")
    o(rf"C:\Users\you\Documents\{ticket}\FINACCTJOURNAL.xlsx")
    o("")
    o("zipzipzip")
    o("")
    o(rf"cat > BLP-{ticket}.txt")
    o("")
    o("DONE")

    save_output(lines)
    save_daily(runs=dict(load_daily()["runs"], **{state["env"]: run_number}))
    remember_ticket(ticket)


def remember_ticket(ticket):
    """Today's BLPs, so MailBLX.py can suggest them for the daily report."""
    number = re.search(r"\d+", str(ticket))
    if not number:
        return
    name = f"BLP-{number.group()}"
    done = load_daily().get("tickets", [])
    if name not in done:
        save_daily(tickets=done + [name])


def save_output(lines):
    text = "\n".join(lines)
    for path in (OUT_PATH, os.path.join(os.getcwd(), "Ultimate_Billing.txt")):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"\n✅ Output saved to:\n{path}")
            return
        except OSError as e:
            print(f"\n⚠️ Could not save to {path}: {e}")
    print("⚠️ The output was NOT saved to a file; copy it from the screen above.")


# ------------------------------------------------------------------ main

def main():
    if load_daily().get("apps_opened"):
        print("ℹ️ MobilePASS/Citrix already opened today, skipping.")
    else:
        open_mobilepass_and_citrix()
    state = {}
    state["unix_user"], state["unix_password"] = load_credentials()
    print("Tip: type 'back' at any question to change your previous answer (Ctrl+C to quit).\n")
    run_wizard(state)


if __name__ == "__main__":
    if CLICK_FLAG in sys.argv:
        sys.exit(0 if click_citrix_continue() else 1)
    try:
        main()
    except (QuitSignal, KeyboardInterrupt):
        print("\n👋 Cancelled.")
    except Exception as e:
        print(f"\n❌ Unexpected error: {e}")
