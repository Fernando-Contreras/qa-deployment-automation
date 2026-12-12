"""Daily report de BLX: llena la pestaña "BLX Daily" y arma el correo en Outlook.

    python MailBLX.py

1. Pide los tickets de hoy (con o sin prefijo, separados por coma, espacio o
   renglón). Línea vacía para terminar.
2. Reescribe la tabla "Planned tasks for today" (la de la derecha sale de ella).
3. Busca tu último reporte enviado a Morgan y abre un mail nuevo con los mismos
   destinatarios y firma, las tablas nuevas y la fecha de hoy en el asunto.
   NO lo envía: lo revisas tú.
"""

import re
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import win32com.client as win32

from BLXBilling import load_daily

EXCEL_PATH = Path.home() / "Documents" / "TLC" / "QG Scope Analysis.xlsx"
SHEET_NAME = "BLX Daily"
TICKET_URL = "https://jira.example.com/browse/"
RECIPIENT = "morgan"
SUBJECT = "Daily report"
GREETING = "Hi team"
TABLE_TITLES = ("Planned tasks for today", "Actual status of testing")

PR_SMTP_ADDRESS = "http://schemas.microsoft.com/mapi/proptag/0x39FE001F"
PR_CONTENT_ID = "http://schemas.microsoft.com/mapi/proptag/0x3712001F"

FIRST_ROW = 4
MAX_TICKETS = 16  # de la fila 20 hacia abajo hay notas sueltas en la columna D

# Por tipo de ticket: (Type, Task Summary, tiempo). Summary None = igual al Type.
KINDS = {
    "BLP": ("TDR", "Billing & Journaling", "45m"),
    "VALPRJ": ("Regression", "Regression", "1h"),
    "--": ("TDR", "Billing & Journaling", "30m"),
}
NO_TICKET = "--"

XL_PASTE_FORMATS = -4122
XL_UNDERLINE = 2
LINK_BLUE = 0xC16305  # BGR
OL_FOLDER_SENT = 5
OL_MAIL_CLASS = 43


def guess_prefix(number):
    """Número sin prefijo: los BLP van en 10000-89999 (hoy ~17000); lo demás,
    VALPRJ (98000+). Si escribes el prefijo, siempre manda el prefijo."""
    return "BLP" if 10000 <= int(number) < 90000 else "VALPRJ"


def kind_of(ticket):
    return KINDS[ticket.split("-")[0] if ticket != NO_TICKET else NO_TICKET]


def parse_tickets(text):
    """'17274, VALPRJ-109158' -> ['BLP-22847', 'VALPRJ-109158'].
    Un '--' suelto es el TDR de siempre, sin ticket."""
    tickets = []
    pattern = r"(?:(BLP|VALPRJ)\s*-?\s*)?(?<!\d)(\d{4,7})(?!\d)|(?<![\w-])--(?![\w-])"
    for match in re.finditer(pattern, text, re.IGNORECASE):
        if match.group(2):
            ticket = f"{(match.group(1) or guess_prefix(match.group(2))).upper()}-{match.group(2)}"
        else:
            ticket = NO_TICKET
        if ticket == NO_TICKET or ticket not in tickets:
            tickets.append(ticket)
    return tickets


def billing_tickets():
    """Los BLP que BLXBilling.py generó hoy."""
    return load_daily().get("tickets", [])


def ask_tickets(done=()):
    if done:
        print(f"Veo que hoy hiciste en BLXBilling: {', '.join(done)}")
        print("¿Algo más (regression, etc.)? Pégalo y da Enter en una línea vacía.")
        print("Enter sin nada = solo esos.")
    else:
        print("Tickets de BLX de hoy (pega la lista y da Enter en una línea vacía).")
        print("Enter sin nada, o '--', es el TDR sin ticket (30m).")
    lines = []
    while True:
        try:
            line = input("> ").strip()
        except EOFError:
            break
        if not line:
            break
        lines.append(line)
    typed = parse_tickets("\n".join(lines))
    return list(done) + [t for t in typed if t not in done] or [NO_TICKET]


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------


def open_workbook():
    excel = win32.Dispatch("Excel.Application")
    excel.Visible = True

    for book in excel.Workbooks:
        if book.Name.lower() == EXCEL_PATH.name.lower():
            if book.FullName.lower() != str(EXCEL_PATH).lower():
                sys.exit(
                    f"Tienes abierto otro {book.Name} ({book.FullName}).\n"
                    f"Ciérralo; el reporte usa {EXCEL_PATH}"
                )
            return book

    return excel.Workbooks.Open(str(EXCEL_PATH), ReadOnly=False)


def last_used_row(ws):
    """Última fila de la tabla actual (B o J con algo, sin huecos)."""
    row = FIRST_ROW
    while ws.Cells(row, 2).Value is not None or ws.Cells(row, 10).Formula != "":
        row += 1
    return row - 1


def fill_sheet(ws, tickets):
    """Reescribe las tablas con los tickets y devuelve la última fila usada."""
    old_last = last_used_row(ws)
    new_last = FIRST_ROW + len(tickets) - 1

    # Todas las filas heredan el formato de la fila 4, la única que siempre
    # existe (las demás se limpian cuando hay un día con menos tickets).
    for row in range(FIRST_ROW + 1, new_last + 1):
        for first, last in (("B", "G"), ("J", "P")):
            ws.Range(f"{first}{FIRST_ROW}:{last}{FIRST_ROW}").Copy()
            ws.Range(f"{first}{row}:{last}{row}").PasteSpecial(XL_PASTE_FORMATS)
        ws.Rows(row).RowHeight = ws.Rows(FIRST_ROW).RowHeight

    # Filas que sobran: fuera, para que la tabla derecha no muestre ceros.
    for row in range(new_last + 1, old_last + 1):
        for address in (f"B{row}:G{row}", f"J{row}:P{row}"):
            ws.Range(address).Hyperlinks.Delete()
            ws.Range(address).Clear()

    # TDR = 1, Regression = 2; sin ningún TDR en el día, Regression sube a 1.
    has_tdr = any(kind_of(t)[0] == "TDR" for t in tickets)

    for index, ticket in enumerate(tickets):
        row = FIRST_ROW + index
        kind, summary, duration = kind_of(ticket)

        ws.Range(f"B{row}").Value = 2 if has_tdr and kind != "TDR" else 1
        ws.Range(f"C{row}").Value = kind
        ws.Range(f"E{row}").Value = summary
        ws.Range(f"F{row}").Value = duration
        ws.Range(f"G{row}").Formula = "=TODAY()"

        cell = ws.Range(f"D{row}")
        cell.Hyperlinks.Delete()
        cell.Value = ticket
        if ticket != NO_TICKET:
            ws.Hyperlinks.Add(Anchor=cell, Address=TICKET_URL + ticket, TextToDisplay=ticket)
        # Hyperlinks.Delete/Add se llevan relleno y bordes: se copia el formato
        # de la columna C y se vuelve a pintar como link.
        ws.Range(f"C{row}").Copy()
        cell.PasteSpecial(XL_PASTE_FORMATS)
        cell.Font.Color = LINK_BLUE
        cell.Font.Underline = XL_UNDERLINE

        for column, source in zip("JKLM", "BCDE"):
            ws.Range(f"{column}{row}").Formula = f"={source}{row}"
        ws.Range(f"N{row}").Value = "Done"
        ws.Range(f"O{row}").Formula = f"=F{row}"
        ws.Range(f"P{row}").Value = None

    ws.Calculate()
    return new_last


# ---------------------------------------------------------------------------
# Outlook
# ---------------------------------------------------------------------------


def find_last_report(outlook):
    """El mail más reciente de Sent Items para Morgan que traiga las dos tablas."""
    items = outlook.GetNamespace("MAPI").GetDefaultFolder(OL_FOLDER_SENT).Items
    items.Sort("[SentOn]", True)

    item = items.GetFirst()
    checked = 0
    while item is not None and checked < 500:
        if item.Class == OL_MAIL_CLASS and any(
            RECIPIENT in r.Name.lower() for r in item.Recipients
        ):
            body = " ".join((item.Body or "").split())
            if all(title in body for title in TABLE_TITLES):
                return item
        item = items.GetNext()
        checked += 1
    return None


def open_mail():
    """Respaldo: el mail que tengas abierto."""
    outlook = win32.Dispatch("Outlook.Application")
    print("No encontré el reporte en Sent. Abre el mail en su ventana... esperando.")
    while True:
        inspector = outlook.ActiveInspector()
        if inspector is not None:
            return inspector.CurrentItem
        time.sleep(2)


def find_text(doc, text, start=0):
    """Posición del párrafo que contiene `text` a partir de `start`, o None."""
    for paragraph in doc.Paragraphs:
        rng = paragraph.Range
        if rng.Start >= start and rng.Text.strip().startswith(text):
            return rng.Start, rng.End
    return None


def find_table(doc, title):
    for index in range(1, doc.Tables.Count + 1):
        table = doc.Tables(index)
        if title in table.Range.Text:
            return table
    return None


def rewrite_body(doc, ws, last_row):
    """Deja solo el reporte anterior (saludo + tablas + firma) y cambia las
    tablas por las de hoy. Así la firma y el logo quedan tal cual."""
    greeting = find_text(doc, GREETING)
    if greeting is None:
        raise RuntimeError(f"El mail no tiene el saludo '{GREETING}...'")

    # Historial más viejo, debajo de la firma.
    older = find_text(doc, "From:", greeting[1])
    if older:
        doc.Range(older[0], doc.Content.End).Delete()
    # Encabezado From/Sent/To del reply, arriba del saludo.
    if greeting[0] > 0:
        doc.Range(0, greeting[0]).Delete()

    # Primero la de abajo, para no mover la posición de la de arriba.
    for title, columns in zip(reversed(TABLE_TITLES), ("J{}:P{}", "B{}:G{}")):
        table = find_table(doc, title)
        if table is None:
            raise RuntimeError(f"El mail no tiene la tabla '{title}'")
        start = table.Range.Start
        table.Delete()
        ws.Range(columns.format(2, last_row)).Copy()
        doc.Range(start, start).Paste()


def smtp_address(recipient):
    try:
        return recipient.PropertyAccessor.GetProperty(PR_SMTP_ADDRESS)
    except Exception:
        return recipient.Address


def copy_mail(outlook, previous):
    """Mail nuevo con los destinatarios, cuerpo e imágenes de `previous`.

    No usa ReplyAll: Outlook lo rechaza si ese mail tiene una respuesta a medias
    en el panel de lectura."""
    mail = outlook.CreateItem(0)
    for recipient in previous.Recipients:
        mail.Recipients.Add(smtp_address(recipient)).Type = recipient.Type  # To/Cc/Bcc
    mail.Recipients.ResolveAll()
    mail.HTMLBody = previous.HTMLBody

    # El logo de la firma es un adjunto referenciado por Content-ID.
    with tempfile.TemporaryDirectory() as folder:
        for index, attachment in enumerate(previous.Attachments):
            try:
                content_id = attachment.PropertyAccessor.GetProperty(PR_CONTENT_ID)
            except Exception:
                continue
            if not content_id:
                continue
            path = Path(folder) / str(index) / attachment.FileName
            path.parent.mkdir()
            attachment.SaveAsFile(str(path))
            added = mail.Attachments.Add(str(path))
            added.PropertyAccessor.SetProperty(PR_CONTENT_ID, content_id)
    return mail


def create_mail(ws, last_row):
    outlook = win32.Dispatch("Outlook.Application")
    previous = find_last_report(outlook) or open_mail()
    print(f"Basado en: {previous.Subject}")

    mail = copy_mail(outlook, previous)
    mail.Subject = f"{SUBJECT} {date.today():%m/%d/%Y}"
    mail.Display()
    rewrite_body(mail.GetInspector.WordEditor, ws, last_row)
    return mail


def confirm(tickets):
    if len(tickets) > MAX_TICKETS:
        sys.exit(f"Máximo {MAX_TICKETS} tickets; llegaron {len(tickets)}.")
    print("\n" + "\n".join(f"  {t}  ({kind_of(t)[0]}, {kind_of(t)[2]})" for t in tickets))
    return input("\n¿Correcto? (y/n): ").strip().lower() == "y"


def main():
    done = billing_tickets()
    tickets = ask_tickets(done)
    if not confirm(tickets):
        if not done:
            sys.exit("Cancelado, no se tocó nada.")
        print("\nVa de nuevo, ahora escribe TODA la lista a mano.")
        tickets = ask_tickets()
        if not confirm(tickets):
            sys.exit("Cancelado, no se tocó nada.")

    wb = open_workbook()
    ws = wb.Worksheets(SHEET_NAME)
    last_row = fill_sheet(ws, tickets)
    wb.Save()
    print(f"Excel actualizado hasta la fila {last_row}.")

    create_mail(ws, last_row)
    print("Mail listo; revísalo y dale Send.")


if __name__ == "__main__":
    main()
