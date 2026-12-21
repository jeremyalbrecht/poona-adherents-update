"""Writing the Poona export into the cashier database (function/db.py)."""

import json
from datetime import date

import pytest

from conftest import query
from function import db
from function.func import PoonaUpdate

TODAY = date(2026, 10, 15)  # season 2026-2027
HEADER = ["Nom", "Licence", "Date de naissance", "Email", "Tarif", "Sexe"]


def export(*rows):
    return [HEADER] + [list(r) for r in rows]


MARIE = ("DUPONT Marie", "07000001", "04/05/1990", "Marie@Example.com", "Adulte", "")
LUCAS = ("MARTIN Lucas", "07000002", "12/01/2012", "parent@example.com", "Jeune", "")


def sync(connect, rows, **kw):
    with connect() as conn:
        return db.sync_members(conn, rows, TODAY, **kw)


def roster(connect):
    return query(connect, "select m.full_name, m.licence, t.name from memberships r "
                          "join members m on m.id = r.member_id join membership_types t on t.id = r.membership_type_id "
                          "where r.season_id = '2026-2027' order by m.full_name")


# -- parsing ----------------------------------------------------------------


def test_parsers():
    assert db.normalise_licence("07000001") == "7000001"
    assert db.parse_birth_date("04/05/1990") == date(1990, 5, 4)
    assert db.parse_birth_date("1990-05-04") == date(1990, 5, 4)
    assert db.parse_birth_date("04-05-1990") == date(1990, 5, 4)
    assert db.parse_birth_date("31/02/1990") is None
    assert (db.parse_sex("Féminin"), db.parse_sex("H"), db.parse_sex("")) == ("F", "H", None)
    assert db.season_of(date(2026, 8, 31))[0] == "2025-2026"
    assert db.season_of(date(2026, 9, 1))[0] == "2026-2027"


def test_an_export_without_a_licence_column_is_refused():
    with pytest.raises(ValueError, match="Licence"):
        db.member_rows([["Nom", "Email"], ["X", "x@y"]])


# -- sync -------------------------------------------------------------------


def test_new_licensees_become_members_on_this_seasons_roster(cashier_db):
    report = sync(cashier_db, export(MARIE, LUCAS))

    assert (report["inserted"], report["added_to_roster"]) == (["DUPONT Marie", "MARTIN Lucas"],) * 2
    # The season did not exist yet: created, as « Ouvrir l'exercice » would.
    assert report["season_created"] is True
    assert query(cashier_db, "select full_name, licence, birth_date, email from members order by id") == [
        ("DUPONT Marie", "7000001", date(1990, 5, 4), "marie@example.com"),
        ("MARTIN Lucas", "7000002", date(2012, 1, 12), "parent@example.com"),
    ]
    assert roster(cashier_db) == [("DUPONT Marie", "7000001", "Adulte"), ("MARTIN Lucas", "7000002", "Jeune")]


def test_rerunning_changes_nothing(cashier_db):
    sync(cashier_db, export(MARIE, LUCAS))
    report = sync(cashier_db, export(MARIE, LUCAS))
    assert (report["inserted"], report["updated"], report["unchanged"], report["added_to_roster"]) == ([], [], 2, [])


def test_a_known_licence_is_updated_in_place_and_keeps_its_id(cashier_db):
    sync(cashier_db, export(MARIE))
    [(mid,)] = query(cashier_db, "select id from members")

    report = sync(cashier_db, export(("DUPONT-LEROY Marie", "7000001", "04/05/1990", "new@example.com", "Compétition", "F")))

    assert report["updated"] == ["DUPONT-LEROY Marie"] and report["tarif_changed"] == ["DUPONT-LEROY Marie"]
    # The e-mail is the login: a different one in Poona is reported, not applied.
    assert report["email_differs"] == ["DUPONT-LEROY Marie"]
    assert query(cashier_db, "select id, full_name, email, sex from members") == [
        (mid, "DUPONT-LEROY Marie", "marie@example.com", "F")]
    assert roster(cashier_db) == [("DUPONT-LEROY Marie", "7000001", "Compétition")]


def test_an_empty_email_never_erases_the_one_on_file(cashier_db):
    sync(cashier_db, export(MARIE))
    sync(cashier_db, export(("DUPONT Marie", "07000001", "04/05/1990", "", "Adulte", "")))
    assert query(cashier_db, "select email from members") == [("marie@example.com",)]


def test_a_missing_email_is_filled_in(cashier_db):
    sync(cashier_db, export(("DUPONT Marie", "07000001", "", "", "Adulte", "")))
    report = sync(cashier_db, export(MARIE))
    assert report["updated"] == ["DUPONT Marie"]
    assert query(cashier_db, "select email from members") == [("marie@example.com",)]


def test_a_member_without_licence_gets_it_by_name(cashier_db):
    with cashier_db() as conn:
        conn.execute("insert into members (full_name) values ('Marie Dupont')")
    report = sync(cashier_db, export(MARIE))

    assert report["licence_attached"] == ["DUPONT Marie"] and report["inserted"] == []
    assert query(cashier_db, "select count(*), max(licence) from members") == [(1, "7000001")]


def test_last_seasons_members_stay_and_absent_ones_are_only_reported(cashier_db):
    sync(cashier_db, export(MARIE, LUCAS))
    report = sync(cashier_db, export(MARIE))

    assert report["missing_from_export"] == ["MARTIN Lucas"]
    assert roster(cashier_db)[1][0] == "MARTIN Lucas"  # not removed


def test_rows_without_licence_are_skipped_and_reported(cashier_db):
    report = sync(cashier_db, export(MARIE, ("SANS Licence", "", "", "", "Adulte", "")))
    assert report["skipped"] == ["SANS Licence"]
    assert query(cashier_db, "select count(*) from members") == [(1,)]


def test_a_dry_run_reports_and_writes_nothing(cashier_db):
    report = sync(cashier_db, export(MARIE), dry_run=True)
    assert report["inserted"] == ["DUPONT Marie"] and report["dry_run"] is True
    assert query(cashier_db, "select count(*) from members") == [(0,)]
    assert query(cashier_db, "select count(*) from seasons where id = '2026-2027'") == [(0,)]


def test_an_empty_export_is_refused(cashier_db):
    with pytest.raises(ValueError, match="empty"):
        sync(cashier_db, [HEADER])


# -- the HTTP handler ---------------------------------------------------------


async def drive(updater, method="GET", query_string=b"", origin=None):
    sent = []

    async def send(message):
        sent.append(message)

    headers = [[b"origin", origin.encode()]] if origin else []
    await updater.handle({"type": "http", "method": method, "path": "/",
                          "query_string": query_string, "headers": headers}, None, send)
    return sent


def make_updater(connect):
    updater = PoonaUpdate(db_factory=connect, now=lambda: __import__("datetime").datetime(2026, 10, 15))
    updater.cors_origins = {"https://cashier.augny-badminton.fr"}
    csv = "Nom;Prénom;Licence;Date naissance;Email;Tarif\nDUPONT;Marie;07000001;04/05/1990;marie@example.com;Adulte\n"

    async def fetch():
        return csv.encode()

    updater._fetch_csv = fetch
    return updater


@pytest.mark.asyncio
async def test_handle_syncs_and_lets_the_cashier_read_the_report(cashier_db):
    sent = await drive(make_updater(cashier_db), origin="https://cashier.augny-badminton.fr")

    assert sent[0]["status"] == 200
    assert [b"access-control-allow-origin", b"https://cashier.augny-badminton.fr"] in sent[0]["headers"]
    assert json.loads(sent[1]["body"])["inserted"] == ["DUPONT Marie"]
    assert roster(cashier_db) == [("DUPONT Marie", "7000001", "Adulte")]


@pytest.mark.asyncio
async def test_handle_dry_run_writes_nothing(cashier_db):
    sent = await drive(make_updater(cashier_db), query_string=b"dry_run=1")
    assert json.loads(sent[1]["body"])["dry_run"] is True
    assert query(cashier_db, "select count(*) from members") == [(0,)]


@pytest.mark.asyncio
async def test_a_preflight_never_logs_in(cashier_db):
    updater = make_updater(cashier_db)
    updater._fetch_csv = lambda: pytest.fail("a preflight started a sync")
    sent = await drive(updater, method="OPTIONS", origin="https://cashier.augny-badminton.fr")
    assert sent[0]["status"] == 204
