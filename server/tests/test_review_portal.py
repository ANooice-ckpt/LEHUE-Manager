"""Real portal state and writes using only temporary databases and synthetic tasks."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from test_freeze_p0 import EVENING, MORNING, _clock, _subject
from test_web_admin import _reload_stack


@pytest.fixture
def study(monkeypatch, tmp_path):
    monkeypatch.setenv("QUESTIONNAIRE_EVENING_CUTOFF_HOUR", "12")
    _, dbmod, _, _, _, main = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.participant import service as portal
    _subject(dbmod)
    return portal, dbmod, portal.generate_portal_token("001"), main


def test_first_morning_and_next_morning_show_recording_day(study, monkeypatch):
    portal, _, token, _ = study
    _clock(monkeypatch, portal, "2026-09-01T08:00")
    first = portal.portal_state(token)
    assert first["study_day"] == 1 and first["experiment_date_local"] == "2026-09-01"
    assert first["forms"] == first["lighting_tasks"] == []
    assert first["field_reminders"]["morning_restart"]["first_day"]
    _clock(monkeypatch, portal, "2026-09-01T23:00")
    portal.submit_questionnaire(token, "evening", EVENING, "2026-09-01")
    evening = portal.portal_state(token)["field_reminders"]
    assert evening["evening_charge"]["show"] and not evening["morning_restart"]["show"]
    _clock(monkeypatch, portal, "2026-09-02T08:00")
    morning = portal.portal_state(token)
    assert morning["study_day"] == 2 and morning["lighting_tasks"][0]["study_day"] == 1
    assert morning["field_reminders"]["morning_restart"]["show"]
    assert not morning["field_reminders"]["evening_charge"]["show"]


@pytest.mark.parametrize("hour", [8, 16])
def test_final_day_stays_capped_with_and_without_admin_action(study, hour):
    from app.modules.study.schedule import study_schedule
    _, dbmod, _, _ = study
    with dbmod.db() as conn:
        subject = dict(conn.execute("SELECT * FROM study_subjects").fetchone())
    day = date(2026, 9, 14)
    for closing in [False, True]:
        if closing:
            subject.update(final_end="2026-09-14", awaiting_final_morning=1)
        schedule = study_schedule(subject, datetime(2026, 9, 15, hour))
        assert schedule.study_day == schedule.total_days == 14
        assert schedule.due_forms == {"morning": day, "evening": day}
        assert schedule.display_date == schedule.due_lighting == day
        assert schedule.closing == closing and not schedule.needs_recording


def test_historical_receipt_and_retry_retain_both_clocks(study, monkeypatch):
    portal, dbmod, token, main = study
    _clock(monkeypatch, portal, "2026-09-12T08:00")
    url = f"/api/v1/portal/{token}"
    body = {"answers": MORNING, "date_local": "2026-09-01", "form_version": "formal_v1",
            "client_submitted_at_utc": "2026-09-11T23:50:00+08:00"}
    with TestClient(main.app) as client:
        submitted = client.post(url + "/questionnaires/morning", json=body).json()
        assert submitted["client_submitted_at_utc"] == "2026-09-11T15:50:00Z"
        assert submitted["submitted_at_utc"] == "2026-09-12T00:00:00Z"
        state = client.get(url).json()
        assert all(x["task_id"] != "morning:2026-09-01" for x in state["forms"])
        receipt = {"morning:2026-09-01": {
            "form_version": body["form_version"],
            "submitted_at_utc": submitted["submitted_at_utc"],
            "client_submitted_at_utc": submitted["client_submitted_at_utc"],
        }}
        assert state["questionnaire_receipts"] == receipt
        _clock(monkeypatch, portal, "2026-09-13T15:00")
        body["client_submitted_at_utc"] = "2026-09-13T06:00:00Z"
        retry = client.post(url + "/questionnaires/morning", json=body).json()
        assert retry == {**submitted, "duplicate": True}
        conflict = {**body, "answers": {**MORNING, "wake_time": "09:00"}}
        assert client.post(url + "/questionnaires/morning", json=conflict).status_code == 400
        assert client.get(url).json()["questionnaire_receipts"] == receipt
        for change in ({"form_version": "obsolete"}, {"date_local": ""}, {"client_submitted_at_utc": "no zone"}):
            assert client.post(url + "/questionnaires/morning", json={**body, **change}).status_code == 400
    with dbmod.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM questionnaire_responses").fetchone()[0] == 1


@pytest.mark.parametrize("same_answers", [True, False])
def test_concurrent_tab_submissions_keep_the_first_answers_and_timestamp(study, monkeypatch, same_answers):
    portal, dbmod, token, _ = study
    _clock(monkeypatch, portal, "2026-09-15T08:00")
    wait = Barrier(2)
    original = portal.validate_answers

    def validate_together(*args):
        answers = original(*args)
        wait.wait(timeout=10)
        return answers

    monkeypatch.setattr(portal, "validate_answers", validate_together)
    attempts = {
        "2026-09-14T23:01:00Z": MORNING,
        "2026-09-14T23:02:00Z": MORNING if same_answers else {**MORNING, "wake_time": "09:30"},
    }

    def submit(stamp):
        try:
            return portal.submit_questionnaire(token, "morning", attempts[stamp], "2026-09-14",
                                               form_version="formal_v1", client_submitted_at_utc=stamp)
        except ValueError as exc:
            assert "已经提交" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, attempts))
    winner, = [r for r in results if r and not r.get("duplicate")]
    if same_answers:
        assert {**winner, "duplicate": True} in results
    else:
        assert results.count(None) == 1
    with dbmod.db() as conn:
        record, = conn.execute("SELECT answers_json,client_submitted_at_utc FROM questionnaire_responses")
    assert record["client_submitted_at_utc"] == winner["client_submitted_at_utc"]
    assert json.loads(record["answers_json"]) == attempts[record["client_submitted_at_utc"]]


@pytest.mark.parametrize("event", ["reset", "closeout"])
def test_inflight_submit_rechecks_owner_and_lifecycle(study, monkeypatch, event):
    portal, dbmod, token, _ = study
    _clock(monkeypatch, portal, "2026-09-15T08:00")
    validate = portal.validate_answers

    def validate_then_change(*args):
        values = validate(*args)
        if event == "reset":
            portal.generate_portal_token("001")
        else:
            with dbmod.db() as conn:
                conn.execute("UPDATE study_subjects SET status='completed'")
        return values

    monkeypatch.setattr(portal, "validate_answers", validate_then_change)
    with pytest.raises(LookupError if event == "reset" else ValueError):
        portal.submit_questionnaire(token, "morning", MORNING, "2026-09-14")
    with dbmod.db() as conn:
        assert not conn.execute("SELECT 1 FROM questionnaire_responses").fetchone()


@pytest.mark.parametrize("invalid", ["NaN", "Infinity", -0.5, True])
def test_scale_is_discrete_and_finite(invalid):
    from app.modules.questionnaire import get_form, validate_answers
    with pytest.raises(ValueError):
        validate_answers(get_form("morning"), {**MORNING, "sleep_quality": invalid})


def test_v2_metadata_does_not_confuse_recall_or_offline_delivery(study, monkeypatch):
    portal, dbmod, token, main = study
    _clock(monkeypatch, portal, "2026-09-05T00:30")
    with TestClient(main.app) as client:
        url = f"/api/v1/portal/{token}/questionnaires/"
        day = "2026-09-04"
        response = client.post(url + "evening", json=dict(
            form_version="formal_v2", answers=EVENING, date_local=day,
            alertness_at_utc="2026-09-05T00:19:00+08:00", client_submitted_at_utc="2026-09-05T00:25:00+08:00",
        ))
        assert response.is_success, response.text
        hints = portal.portal_state(token)["field_reminders"]
        assert hints["choose_phase"] and hints["evening_charge"]["show"]
        assert not hints["morning_restart"]["show"]
        _clock(monkeypatch, portal, "2026-09-05T08:00")
        recall = {k:v for k,v in MORNING.items() if k != "alertness"}
        # The current task asks the instantaneous item unless explicitly missed.
        assert client.post(url + "morning", json=dict(answers=recall, date_local=day)).status_code == 400
        assert client.post(url + "morning", json=dict(answers=recall, date_local=day, recall_only=True)).is_success
        assert not portal.portal_state(token)["field_reminders"]["choose_phase"]
        _clock(monkeypatch, portal, "2026-09-06T16:00")
        morning = next(x for x in portal.portal_state(token)["forms"] if x["key"] == "morning")
        assert not morning["moment_available"] and morning["questions"][0]["recall_hidden"]
        assert client.post(url + "morning", json=dict(answers=recall, date_local="2026-09-05")).is_success
        offline = dict(form_version="formal_v2", answers=EVENING, date_local="2026-09-05",
                       alertness_at_utc="2026-09-05T22:45:00+08:00", client_submitted_at_utc="2026-09-05T22:47:00+08:00")
        assert client.post(url + "evening", json=offline).is_success
        assert client.post(url + "evening", json=offline).json()["duplicate"]
        assert client.post(url + "evening", json=dict(offline, date_local="2026-09-02")).is_success
        assert client.post(url + "evening", json=dict(offline, date_local="2026-09-03",
                                                      alertness_at_utc="2026-09-05T23:00:00+08:00")).is_success
        assert client.post(url + "morning", json=dict(date_local="2026-09-01", answers=["bad"], recall_only=True)).status_code == 400
    with dbmod.db() as conn:
        rows = {(r["form_key"], r["date_local"]):dict(r) for r in conn.execute("SELECT * FROM questionnaire_responses")}
        assert len(rows) == 6
        assert rows["evening", day]["moment_status"] == "in_window"
        assert rows["morning", day]["moment_status"] == "missed"
        assert rows["morning", "2026-09-05"]["moment_status"] == "missed"
        assert rows["evening", "2026-09-05"]["moment_status"] == "in_window"
        assert rows["evening", "2026-09-05"]["alertness_at_utc"] == "2026-09-05T14:45:00Z"
        assert rows["evening", "2026-09-02"]["moment_status"] == "late"
        assert rows["evening", "2026-09-03"]["moment_status"] == "clock_conflict"


@pytest.mark.parametrize("saved", ["alertness", "next_wake_constraint"])
def test_v2_partial_evening_draft_after_waking_before_morning_receipt(study, monkeypatch, saved):
    portal, dbmod, token, main = study
    day = "2026-09-02"
    _clock(monkeypatch, portal, "2026-09-03T08:00")
    url = f"/api/v1/portal/{token}/questionnaires/"
    missing = "next_wake_constraint" if saved == "alertness" else "alertness"
    answers = {k: v for k, v in EVENING.items() if k != missing}
    observed = "2026-09-02T15:10:00Z" if saved == "alertness" else ""
    body = dict(date_local=day, form_version="formal_v2", answers=answers,
                alertness_at_utc=observed, client_submitted_at_utc="2026-09-03T00:00:00Z")
    with TestClient(main.app) as client:
        evening = url + "evening"
        # Until the participant selects the morning phase, both bedtime items are required.
        assert client.post(evening, json=body).status_code == 400
        assert client.post(evening, json=dict(body, recall_only=True)).status_code == 400
        resumed = dict(body, after_waking=True)
        for change in ({"recall_only": True}, {"after_waking": "true"}, {"form_version": "formal_v1"},
                       {"date_local": "", "client_submitted_at_utc": ""},
                       {"answers": {**answers, saved: ""}, "alertness_at_utc": ""},
                       {"answers": {**answers, "day_mood": ""}}):
            assert client.post(evening, json={**resumed, **change}).status_code == 400
        assert client.post(url + "morning", json=dict(resumed, answers=MORNING)).status_code == 400
        first = client.post(evening, json=resumed)
        assert first.is_success, first.text
        _clock(monkeypatch, portal, "2026-09-03T22:00")
        assert client.post(evening, json=dict(resumed, date_local="2026-09-03")).status_code == 400
        retry = client.post(evening, json=resumed)
        assert retry.json() == {**first.json(), "duplicate": True}
    with dbmod.db() as conn:
        row, = conn.execute("SELECT * FROM questionnaire_responses")
        stored = json.loads(row["answers_json"])
        assert stored[saved] == EVENING[saved] and stored[missing] == ""
        assert row["alertness_at_utc"] == observed
        assert row["moment_status"] == ("in_window" if observed else "missed")


def test_v2_after_waking_reminders_and_global_or_date_holds(study, monkeypatch):
    portal, dbmod, token, _ = study
    day = "2026-09-02"
    _clock(monkeypatch, portal, "2026-09-03T08:00")
    with dbmod.db() as conn:
        for i, value in enumerate([day, ""]):
            conn.execute("""INSERT INTO incidents(incident_uid,participant_id,date_local,hold_contact,
                            created_at_utc,updated_at_utc) VALUES(?,'001',?,1,'now','now')""",(str(i), value))
    portal.submit_questionnaire(token,"morning",MORNING,day)
    state = portal.portal_state(token)
    assert state["reminder_paused"] and state["reminder_paused_dates"] == [day]
    with dbmod.db() as conn:
        conn.execute("UPDATE incidents SET status='closed' WHERE date_local=''")
    state = portal.portal_state(token)
    assert not state["reminder_paused"] and state["reminder_paused_dates"] == [day]
    prior = next(t for t in state["forms"] if t["task_id"] == "evening:"+day)
    assert not prior["moment_available"]
    assert [q["key"] for q in prior["questions"] if q.get("recall_hidden")] == ["alertness", "next_wake_constraint"]
    portal.submit_questionnaire(token,"evening",{k:v for k,v in EVENING.items()
                                                if k not in ("alertness","next_wake_constraint")}, day)


def test_form_export_is_pi_only_and_filters_withdrawals(monkeypatch, tmp_path):
    _, dbmod, _, security, _, main = _reload_stack(monkeypatch, str(tmp_path))
    from app.modules.participant import service as portal
    _subject(dbmod)
    _clock(monkeypatch, portal, "2026-09-03T23:40")
    token = portal.generate_portal_token("001")
    portal.submit_questionnaire(token,"evening",EVENING,"2026-09-03")
    portal.submit_questionnaire(token,"morning",MORNING,"2026-09-02",form_version="formal_v1")
    password = "long-local-test-987"
    for role in ("ra","pi"):
        security.create_admin_user(role,password,role=role)
    url = "/api/v1/web/questionnaires/export"
    with TestClient(main.app) as client:
        assert client.get(url).status_code == 401
        assert client.post("/api/v1/web/login",json=dict(username="ra",password=password)).is_success
        assert client.get(url).status_code == 403
        assert client.post("/api/v1/web/login",json=dict(username="pi",password=password)).is_success
        result = client.get(url)
        assert result.is_success and result.headers['cache-control'] == 'no-store'
        legacy, current = [json.loads(line) for line in result.content.splitlines()]
        assert legacy["form_version"] == "formal_v1" and legacy["answers"] == MORNING
        assert current["form_version"] == "formal_v2" and current["answers"]["wear_events"] == ["none"]
        assert current["moment_status"] == "untimed" and current["wake_date_local"] == "2026-09-04"
        with dbmod.db() as conn:
            conn.execute("UPDATE study_subjects SET status='withdrawn'")
        assert client.get(url).content == b""
        with dbmod.db() as conn:
            assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='questionnaire.export'").fetchone()[0] == 2
