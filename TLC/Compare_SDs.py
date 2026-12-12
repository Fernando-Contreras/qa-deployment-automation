"""Compara Solution Descriptors (yaml) y dice que componentes cambiaron.

Uso:
    python Compare_SDs.py                      (revisa Daily_Envs y lo limpia)
    python Compare_SDs.py <sd> <sd> [<sd> ...] (solo compara)

Solo compara SDs de la misma version (la terminacion del nombre: -T2.3.56.0).
Con mas de dos, compara cada uno contra el siguiente (en orden de fecha) y al
final el primero contra el ultimo.

Al revisar Daily_Envs deja en cada bloque solo el SD mas reciente de cada
version (por la fecha del nombre), sin preguntar.
"""
import argparse
import difflib
import re
import sys
from pathlib import Path

import tlc_config
from SD_Harvest import SD_LINK_RE, block_spans

def parse_sd(text):
    """Lee el yaml de un SD sin PyYAML (no viene instalado en todos los Python).

    Solo cubre lo que trae un SD: bloques anidados 'llave: valor', con valores
    que a veces siguen en la linea de abajo. Con algo mas (listas, bloques | >)
    truena en vez de comparar mal.
    """
    root = {}
    stack = [(-1, root)]  # (sangria, bloque)
    last = None           # (sangria, bloque, llave) del ultimo valor leido
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            continue
        indent = len(line) - len(line.lstrip())
        if last and indent > last[0]:  # el valor anterior continua aqui
            last[1][last[2]] += " " + stripped
            continue
        match = re.match(r"([^:\s][^:]*):(?:\s+(.*))?$", stripped)
        if not match or stripped.startswith("- "):
            raise ValueError(f"linea {number} no soportada: {stripped}")
        key, value = match.group(1), (match.group(2) or "").strip()
        if value[:1] in ("|", ">", "[", "&", "*") or (value[:1] == "{" and value[:2] != "{{"):
            raise ValueError(f"linea {number} no soportada: {stripped}")
        while indent <= stack[-1][0]:
            stack.pop()
        block = stack[-1][1]
        if value:
            block[key] = value
            last = (indent, block, key)
        else:
            block[key] = child = {}
            stack.append((indent, child))
            last = None
    return unquote(root)


def unquote(node):
    if isinstance(node, dict):
        return {key: unquote(value) for key, value in node.items()}
    if len(node) > 1 and node[0] == node[-1] and node[0] in "'\"":
        return node[1:-1]
    return node


SD_HOST = "fileserver"


def to_path(link):
    """file://host/a/b.yaml -> \\\\host\\a\\b.yaml; lo demas se queda igual."""
    link = link.strip().strip("\"'<>")
    if link.lower().startswith("file:"):
        rest = re.sub(r"^file:[/\\]*", "", link, flags=re.IGNORECASE)
        if re.match(r"[A-Za-z]:", rest):
            return Path(rest)
        return Path("\\\\" + rest.replace("/", "\\"))
    return Path(link)


def fix_host(link):
    """Corrige un host mal tecleado (srotage004mb). None si no hay nada que corregir."""
    match = re.match(r"(file:[/\\]+)([^/\\]+)(.*)$", link, re.IGNORECASE)
    if not match or match.group(2).lower() == SD_HOST:
        return None
    if difflib.SequenceMatcher(None, match.group(2).lower(), SD_HOST).ratio() < 0.8:
        return None
    return match.group(1) + SD_HOST + match.group(3)


def load_sd(link):
    """-> dict del SD. Levanta ValueError si no se puede leer."""
    fixed = fix_host(link)
    if fixed:
        print(f"OJO, link mal escrito (corrigelo): {link}\n  lo leo de {SD_HOST}")
        link = fixed
    try:
        data = parse_sd(to_path(link).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise ValueError(f"No pude leer el SD {link}\n  {error}") from error
    if not data:
        raise ValueError(f"El archivo no parece un SD: {link}")
    return data


def file_stem(link):
    return re.sub(r"\.ya?ml$", "", re.split(r"[/\\]", link)[-1], flags=re.IGNORECASE)


def sd_version(link):
    """...-r20261127160909-T2.3.56.0.yaml -> 'T2.3.56.0' (None si no se reconoce)."""
    match = re.search(r"-r\d{14}-(.+)$", file_stem(link))
    return match.group(1).upper() if match else None


def sd_date(link):
    match = re.search(r"-r(\d{14})-", file_stem(link))
    return match.group(1) if match else ""


def group_by_version(links):
    """{version: [links sin repetir, del mas viejo al mas nuevo]}"""
    groups = {}
    # Mismo nombre de archivo = mismo SD: no hay nada que comparar.
    for link in {file_stem(link).lower(): link for link in links}.values():
        groups.setdefault(sd_version(link), []).append(link)
    return {version: sorted(group, key=sd_date) for version, group in groups.items()}


def compare_chain(links):
    """Cada SD contra el siguiente y, con 3 o mas, el primero contra el ultimo.

    -> (se_leyeron_todos, hubo_diferencias)
    """
    loaded, ok, different = [], True, False
    for link in links:
        try:
            loaded.append(load_sd(link))
        except ValueError as error:
            print(error)
            ok = False
    last = len(loaded) - 1
    pairs = [(i, i + 1) for i in range(last)]
    if last > 1:
        pairs.append((0, last))
    for number, (i, j) in enumerate(pairs, 1):
        total = " (total: primero contra ultimo)" if j - i > 1 else ""
        print(f"\n--- Comparacion {number} de {len(pairs)}: "
              f"SD {i + 1} vs SD {j + 1}{total} ---")
        different = report(loaded[i], loaded[j]) or different
    return ok, different


def compare_links(links):
    """Links dados a mano: si hay versiones distintas no se compara nada."""
    groups = group_by_version(links)
    if None in groups:
        print("No reconozco la version de:\n  " + "\n  ".join(groups[None]))
        return 1
    if len(groups) > 1:
        print("NO se comparan: son versiones distintas.")
        for version, group in groups.items():
            for link in group:
                print(f"  {version}: {link}")
        return 1
    group = next(iter(groups.values()), [])
    if len(group) < 2:
        if len(links) > 1:
            print("Es el mismo SD (mismo nombre): no hay nada que comparar.")
            return 0
        print("Se necesitan al menos dos SD.")
        return 1
    return 0 if compare_chain(group)[0] else 1


def block_title(block):
    return block.splitlines()[0].strip(" #*\r")


def remove_old_sds(text, removals):
    """Quita de cada bloque las lineas de los SD viejos.

    removals = {titulo_del_bloque: (viejos, los_que_se_quedan)}
    """
    for start, end in reversed(block_spans(text)):
        block = text[start:end]
        if block_title(block) not in removals:
            continue
        old, keep = removals[block_title(block)]
        lines, seen = [], set()
        for line in block.splitlines(keepends=True):
            link = line.strip()
            if link in old:
                continue
            if SD_LINK_RE.fullmatch(link):
                name = file_stem(link).lower()
                if name in seen:  # el mismo SD pegado dos veces
                    continue
                seen.add(name)
            if link in keep and fix_host(link):  # de paso, el host mal escrito
                line = line.replace(link, fix_host(link))
            lines.append(line)
        text = text[:start] + "".join(lines) + text[end:]
    return text


def compare_daily(text):
    """Compara los SDs que estan dentro de un mismo bloque de Daily_Envs.

    -> {titulo: (viejos, nuevos)} de los bloques que hay que limpiar.
    """
    found, removals = False, {}
    for start, end in block_spans(text):
        block = text[start:end]
        links = SD_LINK_RE.findall(block)
        names = [file_stem(line.strip()).lower() for line in block.splitlines()
                 if SD_LINK_RE.fullmatch(line.strip())]
        repeated = len(names) - len(set(names))
        several = len({file_stem(link).lower() for link in links}) > 1
        if not (several or repeated):
            continue
        found = True
        title = block_title(block)
        print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")
        if repeated:
            print(f"SD repetido (mismo nombre): quito {repeated} linea(s) sin compararlas")
            removals.setdefault(title, (set(), set()))
        if not several:
            continue
        groups = group_by_version(links)
        if len(groups) > 1:
            print("OJO, el bloque mezcla versiones; no se comparan entre si: "
                  + ", ".join(str(v) for v in groups))
        for version, group in groups.items():
            if version is None:
                print("No reconozco la version de:\n  " + "\n  ".join(group))
            elif len(group) < 2:
                print(f"{version}: solo hay un SD, nada que comparar")
            else:
                # Sin haber leido todos no se borra nada.
                if compare_chain(group)[0]:
                    newest = group[-1]
                    old, keep = removals.setdefault(title, (set(), set()))
                    old.update(group[:-1])
                    keep.add(newest)
                    print(f"\nSe queda: {file_stem(newest)} (quito {len(group) - 1})")
                else:
                    print("\nNo quito nada de este grupo: hay un SD que no pude leer.")
    if not found:
        print("Ningun bloque de Daily_Envs tiene SDs que comparar o repetidos.")
    return removals


def components(node, trail=()):
    """{'product.COLLECTIONS.CM_CORE': {version, location, ...}, ...}

    Un componente es cualquier bloque sin sub-bloques; asi no hay que saber
    de antemano que secciones trae el SD.
    """
    if isinstance(node, dict) and any(isinstance(v, dict) for v in node.values()):
        found = {}
        for key, value in node.items():
            found.update(components(value, trail + (str(key),)))
        return found
    return {".".join(trail): node if isinstance(node, dict) else {"value": node}}


def file_name(location):
    return str(location).rstrip("/").rsplit("/", 1)[-1]


def describe(block):
    return block.get("version") or file_name(block.get("location", "")) or str(block)


def field_changes(old, new):
    """Lineas de detalle para un componente que esta en los dos SD."""
    lines = []
    keys = list(old) + [k for k in new if k not in old]
    for key in keys:
        before, after = old.get(key, "(no esta)"), new.get(key, "(no esta)")
        if before == after:
            continue
        # Si cambio la version, el location cambia por consecuencia: solo se
        # muestra cuando es lo unico que lo delata (misma version, otra ruta).
        if (key == "location" and old.get("version") != new.get("version")
                and old.get("version") and new.get("version")):
            continue
        if key == "location" and old.get("version") == new.get("version"):
            lines.append("misma version, pero cambio la ruta:")
        else:
            lines.append(f"{key}:")
        lines.append(f"    antes: {'(vacio)' if before == '' else before}")
        lines.append(f"    ahora: {'(vacio)' if after == '' else after}")
    return lines


def compare(old_sd, new_sd):
    """Regresa (cambiados, agregados, quitados, total_iguales)."""
    old = components({k: v for k, v in old_sd.items() if k != "metadata"})
    new = components({k: v for k, v in new_sd.items() if k != "metadata"})
    changed = {k: field_changes(old[k], new[k]) for k in old if k in new and old[k] != new[k]}
    added = {k: new[k] for k in new if k not in old}
    removed = {k: old[k] for k in old if k not in new}
    same = sum(1 for k in old if k in new and old[k] == new[k])
    return changed, added, removed, same


def report(old_sd, new_sd):
    old_meta, new_meta = old_sd.get("metadata") or {}, new_sd.get("metadata") or {}
    print(f"ANTES: {old_meta.get('name', '?')}")
    print(f"AHORA: {new_meta.get('name', '?')}")

    # El name siempre cambia; lo demas del metadata si vale la pena avisarlo.
    for key in {**old_meta, **new_meta}:
        if key != "name" and old_meta.get(key) != new_meta.get(key):
            print(f"OJO, metadata.{key}: {old_meta.get(key)} -> {new_meta.get(key)}")

    changed, added, removed, same = compare(old_sd, new_sd)
    if not (changed or added or removed):
        print(f"\nSin diferencias en componentes ({same} iguales).")
        return False

    print(f"\n{len(changed)} cambiados, {len(added)} agregados, "
          f"{len(removed)} quitados, {same} iguales")
    print("Cambiaron: " + (", ".join(k.rsplit(".", 1)[-1] for k in changed) or "ninguno"))

    for name, lines in changed.items():
        print(f"\n[CAMBIO] {name}")
        for line in lines:
            print(f"  {line}")
    for name, block in added.items():
        print(f"\n[NUEVO] {name}\n  {describe(block)}")
    for name, block in removed.items():
        print(f"\n[QUITADO] {name}\n  {describe(block)}")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("sds", nargs="*", help="dos o mas SD de la misma version")
    # --daily ya es el default; se sigue aceptando.
    parser.add_argument("--daily", action="store_true", help=argparse.SUPPRESS)
    links = parser.parse_args().sds
    if links:
        return compare_links(links)
    path =Path(tlc_config.DAILY_ENVS_PATH)
    removals = compare_daily(path.read_bytes().decode("utf-8"))
    if removals:
        # Se vuelve a leer: leer los SD tarda y pudiste editar el archivo.
        text = path.read_bytes().decode("utf-8")
        new_text = remove_old_sds(text, removals)
        if new_text != text:
            path.write_bytes(new_text.encode("utf-8"))
            print(f"\nActualizado {path}")
        else:
            print(f"\nNo encontre las lineas a quitar; no se toco {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
