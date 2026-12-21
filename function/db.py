"""Write the Poona licensee export into the cashier app's database.

The schema belongs to augny-cashier (``server/db/schema.ts``): a person is a
``members`` row, keyed by their FFBad licence; being on a season's roster is
a ``memberships`` row (member, season) carrying the tarif
(``membership_types``). The app reads its roster from the latest season with
memberships, so writing this season's rows is what lets a new licensee buy at
the till and sign in.

Nothing is ever deleted: a member keeps their history and balance, and one
Poona no longer lists is only reported. The whole sync is one transaction.
"""

import re
import unicodedata
from datetime import date

REQUIRED = ("Nom", "Licence")


class Rollback(Exception):
    """Raised inside a dry run's transaction to undo it."""


def normalise_licence(raw):
    """As the app's ``normaliseLicence``: upper case, no separators, no leading zero."""
    s = re.sub(r"[^0-9A-Za-z]", "", str(raw or "")).upper().lstrip("0")
    return s or ("0" if str(raw or "").strip() else "")


def _fold(s):
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def _name_key(name):
    """Order-insensitive, accent-insensitive: « DUPONT Marie » = « Marie Dupont »."""
    return " ".join(sorted(t for t in re.split(r"[\s-]+", _fold(name)) if t))


def parse_birth_date(raw):
    """``DD/MM/YYYY`` or ``DD-MM-YYYY`` (Poona) or ISO; anything else is None."""
    s = str(raw or "").strip()
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    m = iso or re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if not m:
        return None
    a, b, c = (int(x) for x in m.groups())
    try:
        return date(a, b, c) if iso else date(c, b, a)
    except ValueError:
        return None


def parse_sex(raw):
    s = _fold(str(raw or "").strip())
    if s in ("f", "femme", "feminin", "dame"):
        return "F"
    if s in ("h", "m", "homme", "masculin", "monsieur"):
        return "H"
    return None


def season_of(today):
    """The club's season (September → August) containing ``today``: ``2026-2027``."""
    start = today.year if today.month >= 9 else today.year - 1
    return f"{start}-{start + 1}", date(start, 9, 1), date(start + 1, 8, 31)


def member_rows(rows):
    """``_transform_rows`` output → dicts, refusing a header without Nom/Licence."""
    if not rows:
        return []
    header = [h.strip() for h in rows[0]]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise ValueError(f"Poona export lacks column(s): {', '.join(missing)}")
    out = []
    for row in rows[1:]:
        r = {h: (row[i].strip() if i < len(row) else "") for i, h in enumerate(header)}
        if r["Nom"] or r["Licence"]:
            out.append(r)
    return out


def sync_members(conn, rows, today, *, dry_run=False):
    """Upsert members by licence and put them on this season's roster.

    - A licence already known → that member is updated (name, birth date,
      sex when the export has one). The **e-mail is only filled when none is
      on file**, never overwritten: it is the member's login (and an admin's
      access to the treasurer pages), and the app may hold a newer one than
      Poona. A difference is reported in ``email_differs``.
    - An unknown licence whose name matches a member **without** a licence →
      that member gets the licence (the sheet era allowed players with none).
    - Otherwise a new member.
    - Each gets this season's membership under its tarif (created if new);
      a changed tarif is updated.
    - A member on this season's roster that Poona no longer lists is
      reported in ``missing_from_export``, never removed.

    Rows without a licence are skipped and reported: nothing could match them
    next time, so each run would create the person again.
    """
    members = member_rows(rows)
    if not members:
        raise ValueError("Poona export is empty: refusing to overwrite the roster")

    report = {"total": 0, "inserted": [], "updated": [], "unchanged": 0, "licence_attached": [],
              "added_to_roster": [], "tarif_changed": [], "skipped": [], "missing_from_export": [],
              "email_differs": [],
              "season": None, "season_created": False}

    def work(cur):
        season_id, starts_on, ends_on = season_of(today)
        report["season"] = season_id
        cur.execute("select 1 from seasons where id = %s", (season_id,))
        if not cur.fetchone():
            # What « Ouvrir l'exercice » on /compta does: a season row. The
            # roster cannot exist without one (memberships reference it).
            cur.execute("insert into seasons (id, starts_on, ends_on) values (%s, %s, %s)",
                        (season_id, starts_on, ends_on))
            report["season_created"] = True

        cur.execute("select id, full_name, licence, birth_date, email, sex from members")
        by_licence, unlicensed = {}, {}
        for mid, name, licence, birth, email, sex in cur.fetchall():
            rec = {"id": mid, "full_name": name, "birth_date": birth, "email": email, "sex": sex}
            if licence:
                by_licence[licence] = rec
            else:
                unlicensed.setdefault(_name_key(name), []).append(rec)

        cur.execute("select name, id from membership_types")
        types = dict(cur.fetchall())
        cur.execute("select member_id, membership_type_id from memberships where season_id = %s", (season_id,))
        roster = dict(cur.fetchall())

        seen = set()
        for r in members:
            name = r["Nom"]
            licence = normalise_licence(r["Licence"])
            if not licence or not name:
                report["skipped"].append(name or r["Licence"])
                continue
            report["total"] += 1
            want = {
                "full_name": name,
                "birth_date": parse_birth_date(r.get("Date de naissance")),
                "email": (r.get("Email") or "").strip().lower() or None,
                "sex": parse_sex(r.get("Sexe")),
            }

            rec = by_licence.get(licence)
            if rec is None:
                candidates = unlicensed.get(_name_key(name), [])
                if len(candidates) == 1:
                    rec = candidates.pop()
                    cur.execute("update members set licence = %s where id = %s", (licence, rec["id"]))
                    by_licence[licence] = rec
                    report["licence_attached"].append(name)

            if rec is None:
                cur.execute(
                    "insert into members (full_name, licence, birth_date, email, sex) "
                    "values (%(full_name)s, %(licence)s, %(birth_date)s, %(email)s, %(sex)s) returning id",
                    want | {"licence": licence})
                rec = {"id": cur.fetchone()[0]} | want
                by_licence[licence] = rec
                report["inserted"].append(name)
            else:
                changes = {k: v for k, v in want.items()
                           if v is not None and v != rec.get(k) and k != "email"}
                on_file = (rec.get("email") or "").lower() or None
                if want["email"] and not on_file:
                    changes["email"] = want["email"]
                elif want["email"] and want["email"] != on_file:
                    report["email_differs"].append(name)
                if changes:
                    sets = ", ".join(f"{k} = %({k})s" for k in changes)
                    cur.execute(f"update members set {sets} where id = %(id)s", changes | {"id": rec["id"]})
                    rec.update(changes)
                    report["updated"].append(name)
                elif name not in report["licence_attached"]:
                    report["unchanged"] += 1

            if rec["id"] in seen:
                continue  # the same licence twice in one export
            seen.add(rec["id"])

            tarif = (r.get("Tarif") or "").strip() or "Non renseigné"
            if tarif not in types:
                cur.execute("insert into membership_types (name) values (%s) returning id", (tarif,))
                types[tarif] = cur.fetchone()[0]
            current = roster.get(rec["id"])
            if current is None:
                cur.execute("insert into memberships (member_id, season_id, membership_type_id) "
                            "values (%s, %s, %s)", (rec["id"], season_id, types[tarif]))
                report["added_to_roster"].append(name)
            elif current != types[tarif]:
                cur.execute("update memberships set membership_type_id = %s "
                            "where member_id = %s and season_id = %s", (types[tarif], rec["id"], season_id))
                report["tarif_changed"].append(name)

        missing = [mid for mid in roster if mid not in seen]
        if missing:
            cur.execute("select full_name from members where id = any(%s) order by full_name", (missing,))
            report["missing_from_export"] = [n for (n,) in cur.fetchall()]

    _in_transaction(conn, dry_run, work)
    report["dry_run"] = dry_run
    return report


def _in_transaction(conn, dry_run, work):
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                work(cur)
                if dry_run:
                    raise Rollback
    except Rollback:
        pass
