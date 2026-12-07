"""Owned intake orchestration; database transactions own mutation and confirmation."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from postgrest.exceptions import APIError
from supabase import Client

from app.config import settings
from app.core.exceptions import AuthorizationError, ValidationError
from app.intake.conversation import interpret, reports_no_other_products, source_suggestions
from app.intake.library import Bundle, Question, load_library, select_question, validate_value
from app.intake.preview import retrieve_context, summarize, verify_context
from app.intake.record_candidates import active_medications, display_frequency, listed, record_value
from app.models.auth import CurrentUser
from app.models.symptom_intake import (
    IntakeAnswer,
    IntakeAnswerBatch,
    IntakeBatchItem,
    IntakeConfirm,
    IntakeMutation,
    IntakeReply,
    IntakeStart,
    RecordOrigin,
    SuggestionOrigin,
)
from app.safety.intake_gate import IntakeSafetyDecision, evaluate_intake_safety, safety_response
from app.safety.triage_floor import SafetyVerdict
from app.services.a2a_task_service import A2ATaskService
from app.services.chat_safety_service import ChatSafetyService
from app.utils.localization import written_language

logger = logging.getLogger(__name__)


class SymptomIntakeService:
    def __init__(self, db: Client, actor: CurrentUser) -> None:
        self.db = db
        self.actor = actor

    def library(self, version: str | None = None) -> Bundle:
        if not settings.symptom_intake_enabled:
            raise ValidationError("Intake unavailable", code="INTAKE_LIBRARY_UNAVAILABLE")
        return load_library(version)

    async def _call(self, action: str, payload: dict[str, Any]) -> Any:
        if self.actor.role != "patient":
            raise self._denial()
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    self.db.rpc(
                        "symptom_intake_operation",
                        {
                            "p_patient_id": str(self.actor.id),
                            "p_action": action,
                            "p_payload": payload,
                        },
                    ).execute
                ),
                timeout=8,
            )
        except APIError as exc:
            if exc.code == "42501":
                raise self._denial() from None
            codes = {
                "INTAKE_REVISION_CONFLICT",
                "INTAKE_MUTATION_CONFLICT",
                "INTAKE_TERMINAL",
                "INTAKE_PREVIEW_STALE",
                "INTAKE_LIBRARY_UNAVAILABLE",
            }
            code = exc.message if exc.message in codes else "INTAKE_PERSISTENCE_UNAVAILABLE"
            raise ValidationError("Intake operation unavailable", code=code) from None
        except (TimeoutError, OSError, httpx.TransportError):
            raise ValidationError(
                "Intake persistence uncertain", code="INTAKE_PERSISTENCE_UNAVAILABLE"
            ) from None
        return result.data

    def _denial(self) -> AuthorizationError:
        return AuthorizationError(
            "Intake unavailable",
            actor_id=str(self.actor.id),
            actor_role=self.actor.role,
            target_type="symptom_intake",
            reason_code="PATIENT_SCOPE_SELF_ONLY",
        )

    async def read(self, intake_id: UUID | str) -> dict[str, Any]:
        return await self._visible(await self._read_row(intake_id))

    async def _read_row(self, intake_id: UUID | str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("read", {"intake_id": str(intake_id)}))

    async def active(self, session_id: str) -> dict[str, Any] | None:
        row = await self._call("active", {"session_id": session_id})
        return await self._visible(row) if isinstance(row, dict) else None

    async def _visible(self, row: dict[str, Any]) -> dict[str, Any]:
        response = self.describe(row)
        if row["status"] in {"collecting", "ready_for_confirmation"}:
            source = await self._source(
                IntakeStart(
                    source_message_id=row["source_message_id"], session_id=row["session_id"]
                )
            )
            response["suggestions"] = source_suggestions(str(source["content"]))
        if row.get("preview"):
            try:
                visible = await verify_context(self.db, row)
            except ValidationError:
                visible = False
            if not visible:
                response.update(preview=None, can_confirm=False, context_stale=True)
        return response

    async def with_medications(self, response: Any) -> Any:
        """Add the patient's active medicines (first eight by name, labelled in the draft
        locale) for the product and concomitant questions while a draft is open. Patient-only
        like the draft itself; never copied into chat, logs or analytics."""
        if not isinstance(response, dict):
            return response
        medications: list[dict[str, Any]] = []
        if response.get("status") in {"collecting", "ready_for_confirmation"}:
            try:
                medications = await active_medications(self.db, str(self.actor.id))
            except ValidationError:
                # The draft result is authoritative; the patient can still type a medicine.
                medications = []
        locale = str(response.get("locale"))
        preview = response.get("preview")
        if isinstance(preview, dict) and response.get("status") in {
            "collecting",
            "ready_for_confirmation",
        }:
            response = {**response, "preview": await self._localized_context(preview, locale)}
        return {**response, "medications": listed(medications, locale)}

    async def _localized_context(self, preview: dict[str, Any], locale: str) -> dict[str, Any]:
        """Display-only frequency for the record context. The saved context stays as retrieved,
        because confirmation compares it with the current record."""
        context = preview.get("context")
        shown = context.get("medications") if isinstance(context, dict) else None
        if not isinstance(context, dict) or not isinstance(shown, list) or not shown:
            return preview
        ids = [str(m["source_id"]) for m in shown if isinstance(m, dict) and m.get("source_id")]
        try:
            records = {
                str(m["id"]): m for m in await active_medications(self.db, str(self.actor.id), ids)
            }
        except ValidationError:
            records = {}
        localized = []
        for med in shown:
            record = records.get(str(med.get("source_id"))) if isinstance(med, dict) else None
            frequency = display_frequency(record or med, locale) if isinstance(med, dict) else ""
            localized.append({**med, "display_frequency": frequency} if frequency else med)
        return {**preview, "context": {**context, "medications": localized}}

    async def report(self, report_id: UUID) -> dict[str, Any]:
        report = cast(dict[str, Any], await self._call("report", {"report_id": str(report_id)}))
        content = report.get("confirmed_content") or {}
        row = {"id": report["intake_id"], "patient_id": str(self.actor.id), "preview": content}
        try:
            visible = await verify_context(self.db, row)
        except ValidationError:
            visible = False
        if not visible:
            report["confirmed_content"] = {**content, "context": None, "context_unavailable": True}
        return report

    async def start(self, data: IntakeStart) -> dict[str, Any]:
        source = await self._source(data)
        decision = evaluate_intake_safety(str(source["content"]), str(source["language"]))
        if decision:
            record = await ChatSafetyService(self.db).record_safely(
                str(self.actor.id),
                {
                    "turn_id": str(source["id"]),
                    "session_id": source["session_id"],
                    "content": source["content"],
                    "audio_url": source.get("audio_url"),
                    "language": source["language"],
                    "intent": decision.verdict.intent,
                    **self._safety(decision),
                },
            )
            self._audit_floor(str(source["id"]), decision)
            return {
                "status": "interrupted_safety",
                "safety": self._safety(decision),
                "persistence_status": record["persistence_status"],
            }
        bundle = self.library()
        profile = await asyncio.to_thread(
            self.db.table("patients")
            .select("timezone")
            .eq("id", str(self.actor.id))
            .single()
            .execute
        )
        timezone, fallback = self._timezone(
            cast(dict[str, Any], profile.data or {}).get("timezone")
        )
        row = await self._call(
            "start",
            {
                **data.model_dump(mode="json"),
                "library_version": bundle.version,
                "library_hash": bundle.checksum,
                "timezone": timezone,
                "timezone_fallback": fallback,
            },
        )
        response = self.describe(row)
        response["suggestions"] = (
            source_suggestions(str(source["content"]))
            if row["source_message_id"] == str(data.source_message_id)
            else {}
        )
        response["existing_draft"] = row["source_message_id"] != str(data.source_message_id)
        return response

    async def _source(self, data: IntakeStart) -> dict[str, Any]:
        result = await asyncio.to_thread(
            self.db.table("chat_messages")
            .select("id,content,language,session_id,role,audio_url")
            .eq("patient_id", str(self.actor.id))
            .eq("id", str(data.source_message_id))
            .execute
        )
        rows = cast(list[dict[str, Any]], result.data or [])
        if (
            not rows
            or rows[0].get("role") != "user"
            or rows[0].get("session_id") != data.session_id
        ):
            raise self._denial()
        return rows[0]

    @staticmethod
    def _timezone(value: Any) -> tuple[str, bool]:
        try:
            ZoneInfo(str(value))
            return str(value), False
        except (ZoneInfoNotFoundError, ValueError):
            return "UTC", True

    def describe(self, row: dict[str, Any]) -> dict[str, Any]:
        response = {
            **row,
            "intake_id": row["id"],
            "current_question": None,
            "library_available": False,
            "can_review": False,
            "can_confirm": False,
        }
        try:
            bundle = self.library(row["library_version"])
        except ValidationError:
            return response
        if bundle.checksum != row["library_hash"] or row.get("database_library_available") is False:
            return response
        response["library_available"] = True
        if row["status"] in {"collecting", "ready_for_confirmation"}:
            question = select_question(bundle, row["answers"])
            response["current_question"] = question.model_dump(mode="json") if question else None
            response["can_review"] = question is None
            response["can_confirm"] = question is None and row["status"] == "ready_for_confirmation"
        response["questions"] = [q.model_dump(mode="json") for q in bundle.questions]
        response["progress"] = {"resolved": len(row["answers"]), "budget": bundle.budget}
        return response

    async def answer(self, intake_id: UUID, data: IntakeAnswer) -> dict[str, Any]:
        row = await self._read_row(intake_id)
        decision = evaluate_intake_safety(self._answer_text(data), data.locale)
        if decision:
            return await self.interrupt(row, data.model_dump(mode="json"), decision)
        bundle = self.library(row["library_version"])
        question = self._checked(bundle, row["answers"], data)
        decision = self._positive_mapping(question, data)
        if decision:
            return await self.interrupt(row, data.model_dump(mode="json"), decision)
        payload = self._answer_payload(intake_id, data, self._provenance(data.input_mode))
        return self.describe(await self._call("answer", payload))

    async def answer_batch(self, intake_id: UUID, data: IntakeAnswerBatch) -> dict[str, Any]:
        """Answers shown together, applied one by one in release order through the same
        checks and revisioned RPC as a single answer. Every item passes the safety floor and
        validation before anything is written. Item ``i`` uses a mutation id derived from the
        batch id and revision ``expected_revision + i``, so repeating the same request replays
        finished items and completes the rest."""
        row = await self._read_row(intake_id)
        request = {
            "expected_revision": data.expected_revision,
            "mutation_id": str(data.mutation_id),
        }
        for item in data.items:
            addition = item.origin.addition if isinstance(item.origin, RecordOrigin) else ""
            decision = evaluate_intake_safety(f"{self._answer_text(item)} {addition}", data.locale)
            if decision:
                return await self.interrupt(row, request, decision)
        bundle = self.library(row["library_version"])
        items = sorted(
            data.items, key=lambda item: bundle.questions.index(bundle.question(item.question_id))
        )
        suggestions: dict[str, str | int] = {}
        if any(isinstance(item.origin, SuggestionOrigin) for item in items):
            source = await self._source(
                IntakeStart(
                    source_message_id=row["source_message_id"], session_id=row["session_id"]
                )
            )
            suggestions = source_suggestions(str(source["content"]))
        record_ids = [
            str(medication_id)
            for item in items
            if isinstance(item.origin, RecordOrigin)
            for medication_id in item.origin.medication_ids
        ]
        medications = (
            await active_medications(self.db, str(self.actor.id), record_ids) if record_ids else []
        )
        answers = dict(row["answers"])
        planned: list[tuple[IntakeAnswer, dict[str, Any]]] = []
        for index, item in enumerate(items):
            value = item.value
            provenance = self._provenance(item.input_mode)
            if isinstance(item.origin, RecordOrigin):
                if item.state != "answered":
                    raise ValidationError("Invalid answer", code="INTAKE_ANSWER_INVALID")
                ids = [str(medication_id) for medication_id in item.origin.medication_ids]
                value = record_value(
                    item.question_id, ids, item.origin.addition, medications, row["locale"]
                )
                provenance = {
                    "provenance": "record_confirmed",
                    "origin": {
                        "kind": "record",
                        "medication_ids": ids,
                        "patient_added": bool(item.origin.addition.strip()),
                    },
                }
            elif (
                isinstance(item.origin, SuggestionOrigin)
                and item.state == "answered"
                and item.question_id in suggestions
                and type(value) is type(suggestions[item.question_id])
                and value == suggestions[item.question_id]
            ):
                provenance = {
                    "provenance": "patient_message_confirmed",
                    "origin": {"kind": "suggestion"},
                }
            answer = IntakeAnswer(
                expected_revision=data.expected_revision + index,
                mutation_id=uuid5(data.mutation_id, f"{index}:{item.question_id}"),
                question_id=item.question_id,
                state=item.state,
                value=value,
                wording=item.wording,
                locale=data.locale,
                input_mode=item.input_mode,
            )
            question = self._checked(bundle, answers, answer)
            decision = self._positive_mapping(question, answer)
            if decision:
                return await self.interrupt(row, request, decision)
            answers[question.id] = {"state": answer.state, "value": answer.value}
            planned.append((answer, provenance))
        result = row
        for answer, provenance in planned:
            result = await self._call("answer", self._answer_payload(intake_id, answer, provenance))
        return self.describe(result)

    @staticmethod
    def _checked(bundle: Bundle, answers: dict[str, Any], data: IntakeAnswer) -> Question:
        question = bundle.question(data.question_id)
        if data.question_id not in answers and select_question(bundle, answers) != question:
            raise ValidationError("Answer the current question", code="INTAKE_ANSWER_INVALID")
        validate_value(question, data.state, data.value)
        return question

    @staticmethod
    def _positive_mapping(question: Question, data: IntakeAnswer) -> IntakeSafetyDecision | None:
        if data.state == "answered" and data.value is True and question.positive_safety_rule:
            verdict = SafetyVerdict(
                intent="mental_health" if "mental" in question.positive_safety_rule else "symptom",
                urgency="emergency",
                reason="Reviewed structured answer mapping",
                safety_rule=question.positive_safety_rule,
            )
            return IntakeSafetyDecision(verdict, safety_response(verdict, data.locale))
        return None

    @staticmethod
    def _provenance(input_mode: str) -> dict[str, Any]:
        return {
            "provenance": "patient_spoken" if input_mode == "voice" else "patient_typed",
            "origin": None,
        }

    @staticmethod
    def _answer_payload(
        intake_id: UUID, data: IntakeAnswer, provenance: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "intake_id": str(intake_id),
            "expected_revision": data.expected_revision,
            "mutation_id": str(data.mutation_id),
            "answer": {
                **data.model_dump(mode="json", exclude={"expected_revision", "mutation_id"}),
                **provenance,
            },
        }

    async def reply(self, intake_id: UUID, data: IntakeReply) -> dict[str, Any]:
        row = await self._read_row(intake_id)
        locale = written_language(data.text, data.locale).value
        decision = evaluate_intake_safety(data.text, locale)
        if decision:
            return await self.interrupt(row, data.model_dump(mode="json"), decision)
        bundle = self.library(row["library_version"])
        question = bundle.question(data.question_id)
        if (
            data.question_id not in row["answers"]
            and select_question(bundle, row["answers"]) != question
        ):
            raise ValidationError("Answer the current question", code="INTAKE_ANSWER_INVALID")
        state, value = interpret(question, data.text)
        return await self.answer(
            intake_id,
            IntakeAnswer(
                expected_revision=data.expected_revision,
                mutation_id=data.mutation_id,
                question_id=data.question_id,
                state=state,
                value=value,
                wording=data.text,
                locale=locale,
                input_mode=data.input_mode,
            ),
        )

    @staticmethod
    def _answer_text(data: IntakeAnswer | IntakeBatchItem) -> str:
        value = data.value
        if isinstance(value, dict):
            text = " ".join(str(v) for v in value.values() if isinstance(v, str))
        else:
            text = value if isinstance(value, str) else ""
        return f"{data.wording} {text}"

    @staticmethod
    def _safety(decision: IntakeSafetyDecision) -> dict[str, Any]:
        return {
            "safety_rule": decision.verdict.safety_rule,
            "rule_version": decision.rule_version,
            "result": "interrupted_safety",
            "response_text": decision.response_text,
        }

    def _audit_floor(self, turn_id: str, decision: IntakeSafetyDecision) -> None:
        """SAFE-002 audit of a floor halt (rule, version, urgency; no text). Keyed by the
        source message (start) or the intake (interrupt), so a repeat adds no row."""
        ChatSafetyService(self.db).schedule_floor_audit(
            str(self.actor.id),
            turn_id,
            decision.verdict.safety_rule,
            decision.verdict.urgency,
        )

    async def interrupt(
        self, row: dict[str, Any], request: dict[str, Any], decision: IntakeSafetyDecision
    ) -> dict[str, Any]:
        safety = self._safety(decision)
        self._audit_floor(str(row["id"]), decision)
        payload = {
            "intake_id": row["id"],
            "expected_revision": request.get("expected_revision", row["revision"]),
            "mutation_id": request.get("mutation_id", str(uuid4())),
            "safety": safety,
        }
        try:
            result = self.describe(await self._call("interrupt", payload))
            result["safety"] = safety
            return result
        except ValidationError:
            return {
                "intake_id": row["id"],
                "status": "interrupted_safety",
                "safety": safety,
                "persistence_status": "uncertain",
            }

    async def cancel(self, intake_id: UUID, data: IntakeMutation) -> dict[str, Any]:
        return self.describe(
            await self._call(
                "cancel", {"intake_id": str(intake_id), **data.model_dump(mode="json")}
            )
        )

    async def preview(self, intake_id: UUID, expected_revision: int) -> dict[str, Any]:
        row = await self._read_row(intake_id)
        decision = self._ledger_safety(row, None)
        if decision:
            return await self.interrupt(row, {}, decision)
        bundle = self.library(row["library_version"])
        decision = self._ledger_safety(row, bundle)
        if decision:
            return await self.interrupt(row, {}, decision)
        if (
            row["status"] == "ready_for_confirmation"
            and row["revision"] == expected_revision + 1
            and await verify_context(self.db, row)
        ):
            return self.describe(row)
        if select_question(bundle, row["answers"]) is not None:
            raise ValidationError("Resolve required questions", code="INTAKE_ANSWER_INVALID")
        context = await retrieve_context(self.db, row)
        summary = summarize(row, bundle)
        product = row["answers"].get("product", {})
        from_list = product.get("provenance") == "record_confirmed"
        if product.get("state") == "answered" and product.get("value", {}).get("concern") is True:
            name = str(product["value"].get("name", ""))
            matched = any(
                str(m.get("name", "")).strip().casefold() == name.strip().casefold()
                for m in context.get("medications", [])
            )
            if from_list:
                label = (
                    "Medicamento de tu lista, confirmado por ti"
                    if row["locale"] == "es-MX"
                    else "Medicine from your list, confirmed by you"
                )
            else:
                label = (
                    (
                        "Producto reportado por el paciente — sin verificar"
                        if matched
                        else "Producto reportado por el paciente, no encontrado en la lista actual — sin verificar"
                    )
                    if row["locale"] == "es-MX"
                    else (
                        "Patient-reported product — unverified"
                        if matched
                        else "Patient-reported product, not on the current medication list — unverified"
                    )
                )
            summary += f"\n{label}: {name}"
        concomitant = row["answers"].get("concomitant", {})
        extra_products = concomitant.get("state") == "answered" and not reports_no_other_products(
            concomitant.get("value")
        )
        if extra_products:
            summary += "\n" + (
                "Los productos y cambios adicionales son reportados por el paciente, sin verificar."
                if row["locale"] == "es-MX"
                else "Additional products and changes are patient-reported and unverified."
            )
        snapshot = {
            "schema_version": "symptom-report/1",
            "answers": row["answers"],
            "context": context,
            "summary": summary,
            "products_from_list_only": from_list and not extra_products,
            "source_message_id": row["source_message_id"],
            "session_id": row["session_id"],
            "locale": row["locale"],
            "timezone": row["timezone"],
            "library_version": bundle.version,
            "library_hash": bundle.checksum,
            "safety": {"rule_version": "triage-floor/1", "result": "no_existing_rule_matched"},
            "selection": self._selection(bundle, row["answers"]),
        }
        return self.describe(
            await self._call(
                "preview",
                {
                    "intake_id": str(intake_id),
                    "expected_revision": expected_revision,
                    "preview": snapshot,
                },
            )
        )

    @staticmethod
    def _selection(bundle: Bundle, answers: dict[str, Any]) -> dict[str, Any]:
        product = answers.get("product", {})
        return {
            q.id: {
                "state": "not_applicable"
                if q.applies_if
                and (
                    product.get("state") != "answered"
                    or product.get("value", {}).get("concern") is not True
                )
                else "not_asked",
                "reason": "no_patient_supplied_product_concern"
                if q.applies_if
                else "question_budget",
            }
            for q in bundle.questions
            if q.id not in answers
        }

    @staticmethod
    def _ledger_safety(row: dict[str, Any], bundle: Bundle | None) -> IntakeSafetyDecision | None:
        for key, answer in row["answers"].items():
            question = bundle.question(key) if bundle else None
            if not answer:
                continue
            text = str(answer.get("wording", "")) + " "
            value = answer.get("value")
            text += (
                " ".join(str(v) for v in value.values() if isinstance(v, str))
                if isinstance(value, dict)
                else (value if isinstance(value, str) else "")
            )
            decision = evaluate_intake_safety(text, row["locale"])
            if decision:
                return decision
            if value is True and question and question.positive_safety_rule:
                verdict = SafetyVerdict(
                    intent="mental_health"
                    if "mental" in question.positive_safety_rule
                    else "symptom",
                    urgency="emergency",
                    reason="Reviewed structured mapping",
                    safety_rule=question.positive_safety_rule,
                )
                return IntakeSafetyDecision(verdict, safety_response(verdict, row["locale"]))
        return None

    async def confirm(self, intake_id: UUID, data: IntakeConfirm) -> dict[str, Any]:
        row = await self._read_row(intake_id)
        payload = {"intake_id": str(intake_id), **data.model_dump(mode="json")}
        if row["status"] == "confirmed":
            confirmed = self.describe(await self._call("confirm", payload))
            return await self._handoff_confirmed_product_concern(confirmed)
        decision = self._ledger_safety(row, None)
        if decision:
            return await self.interrupt(row, {}, decision)
        bundle = self.library(row["library_version"])
        decision = self._ledger_safety(row, bundle)
        if decision:
            return await self.interrupt(row, {}, decision)
        if not self.describe(row)["can_confirm"] or not await verify_context(self.db, row):
            raise ValidationError("Preview must be rebuilt", code="INTAKE_PREVIEW_STALE")
        confirmed = self.describe(await self._call("confirm", payload))
        return await self._handoff_confirmed_product_concern(confirmed)

    async def _handoff_confirmed_product_concern(self, confirmed: dict[str, Any]) -> dict[str, Any]:
        report_id = str(confirmed.get("confirmed_report_id") or "").strip()
        if not report_id:
            return confirmed
        try:
            report = cast(dict[str, Any], await self._call("report", {"report_id": report_id}))
            if not A2ATaskService.confirmed_product_concern(report):
                return confirmed
            medication_id, _medication_name = A2ATaskService.confirmed_medication(report)
            if not medication_id:
                return {
                    **confirmed,
                    "adr_handoff": {
                        "task_id": None,
                        "status": "requires_medication_reconciliation",
                    },
                }
            handoff = await A2ATaskService(self.db).run_symptom_to_pharmacovigilance(
                patient_id=str(self.actor.id),
                payload={
                    "session_id": confirmed.get("session_id") or "default",
                    "symptom_report": report,
                },
            )
            return {
                **confirmed,
                "adr_handoff": {
                    "task_id": handoff.get("task_id"),
                    "status": handoff.get("status"),
                },
            }
        except Exception:
            # Confirmation is authoritative and must not become ambiguous because a
            # downstream worker is temporarily unavailable. An idempotent retry of
            # the same confirmation will retry the report-scoped handoff.
            logger.exception("Confirmed symptom ADR handoff failed", extra={"report_id": report_id})
            return {**confirmed, "adr_handoff": {"task_id": None, "status": "pending"}}
