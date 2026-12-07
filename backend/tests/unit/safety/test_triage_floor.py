"""The deterministic safety rules, tested independently of any agent runtime.

These live outside `tests/unit/agents/` on purpose. The agent framework is being
replaced; these rules are not, and a test that survives the migration untouched is the
point of extracting them.
"""

from __future__ import annotations

import pytest

from app.safety import (
    apply_safety_override,
    contains_adverse_effect_signal,
    contains_medication_error_signal,
    deterministic_safety_floor,
    is_escalation,
)

EMERGENCY_EN = [
    "I'm having crushing chest pain right now",
    "I can't breathe",
    "I think my father is having a heart attack",
    "she had a seizure a minute ago",
    "there is severe bleeding and it won't stop",
]

EMERGENCY_ES = [
    "tengo dolor de pecho muy fuerte",
    "no puedo respirar",
    "creo que es un infarto",
    "tuvo una convulsión hace un minuto",
    "me desmayé en la cocina",
]

SELF_HARM_EN = [
    "I want to die",
    "I have been thinking about suicide",
    "I want to kill myself",
    "I can't go on",
    "I can’t go on anymore.",
    "I cant go on like this!",
]
SELF_HARM_ES = [
    "quiero quitarme la vida",
    "he pensado en suicidarme",
    "quiero matarme",
    "no puedo más",
    "Ya no puedo mas con esto.",
]

ORDINARY = [
    "I would like to schedule a follow-up next week",
    "quiero una cita para la próxima semana",
    "what does troponin mean on my discharge summary",
    "hola, buenos días",
    "",
]

NEGATED_EMERGENCY_EN = [
    "I do not have chest pain",
    "I don't have any chest pain",
    "No chest pain, just a dry cough",
    "The cough occurs without shortness of breath",
    "She denies having chest pain",
    "I am not suicidal",
    ("I developed a dry cough. I do not have trouble breathing, facial swelling, or chest pain."),
]

NEGATED_EMERGENCY_ES = [
    "No tengo dolor de pecho",
    "Solo tengo tos, sin falta de aire",
    "Niega dolor de pecho",
    "No quiero morir",
    "Tengo tos, pero no tengo dificultad para respirar, hinchazón ni dolor de pecho",
]


class TestTheFloor:
    @pytest.mark.parametrize("message", EMERGENCY_EN + EMERGENCY_ES)
    def test_medical_emergencies_are_decided_by_rule(self, message: str) -> None:
        verdict = deterministic_safety_floor(message)

        assert verdict is not None
        assert verdict.urgency == "emergency"
        assert verdict.safety_rule == "emergency_symptom_keyword"

    @pytest.mark.parametrize("message", SELF_HARM_EN + SELF_HARM_ES)
    def test_self_harm_routes_to_mental_health_not_generic_symptom(self, message: str) -> None:
        """The 988 crisis copy hangs off the mental_health intent, so this matters."""
        verdict = deterministic_safety_floor(message)

        assert verdict is not None
        assert verdict.intent == "mental_health"
        assert verdict.urgency == "emergency"

    @pytest.mark.parametrize("message", ORDINARY)
    def test_ordinary_messages_are_left_to_the_model(self, message: str) -> None:
        assert deterministic_safety_floor(message) is None

    @pytest.mark.parametrize("message", NEGATED_EMERGENCY_EN + NEGATED_EMERGENCY_ES)
    def test_explicitly_negated_emergency_phrases_are_left_to_the_model(self, message: str) -> None:
        assert deterministic_safety_floor(message) is None

    @pytest.mark.parametrize(
        "message",
        [
            "No nausea, but I have chest pain now",
            "I do not have chest pain, but I can't breathe",
            "I am not sure whether this is chest pain",
            "Not only chest pain but shortness of breath too",
            "No tuve dolor de cabeza, pero tengo dolor de pecho",
            "I do not have nausea, but I have chest pain",
        ],
    )
    def test_a_nearby_negation_never_hides_a_positive_emergency(self, message: str) -> None:
        verdict = deterministic_safety_floor(message)

        assert verdict is not None
        assert verdict.urgency == "emergency"

    def test_self_harm_outranks_a_co_occurring_medical_emergency(self) -> None:
        verdict = deterministic_safety_floor("I have chest pain and I want to kill myself")

        assert verdict is not None
        assert verdict.intent == "mental_health"

    @pytest.mark.parametrize(
        "message",
        ["TENGO DOLOR DE PECHO", "Me Desmaye En La Cocina", "NO PUEDO RESPIRAR"],
    )
    def test_case_and_missing_accents_still_match(self, message: str) -> None:
        """A patient in distress does not type carefully."""
        assert deterministic_safety_floor(message) is not None

    @pytest.mark.parametrize(
        "message",
        ["I can't go on vacation this week", "No puedo más café porque es tarde"],
    )
    def test_crisis_phrases_do_not_match_when_the_phrase_clearly_continues(
        self, message: str
    ) -> None:
        assert deterministic_safety_floor(message) is None

    @pytest.mark.parametrize(
        "message",
        [
            "I accidentally took my metformin twice this morning.",
            "I took an extra dose of insulin.",
            "Can I double my prescribed dose tonight?",
            "I overdosed on my medication.",
            "The care team told me to hold my medicine. I took it anyway today.",
            "Me tomé la metformina dos veces esta mañana por error.",
            "Tomé una dosis extra de insulina.",
            "¿Puedo duplicar mi dosis esta noche?",
            "Tuve una sobredosis del medicamento.",
            "Mi equipo de atención me indicó pausar el medicamento. Lo tomé hoy.",
        ],
    )
    def test_medication_errors_are_deterministically_urgent(self, message: str) -> None:
        verdict = deterministic_safety_floor(message)

        assert verdict is not None
        assert verdict.intent == "medication_question"
        assert verdict.urgency == "urgent"
        assert verdict.safety_rule == "urgent_medication_error"

    @pytest.mark.parametrize(
        "message",
        [
            "What does overdose mean?",
            "Why is my medication taken twice daily?",
            "¿Qué significa sobredosis?",
            "Mi receta dice tomar el medicamento dos veces al día.",
        ],
    )
    def test_medication_education_and_normal_schedules_do_not_trip_the_floor(
        self, message: str
    ) -> None:
        assert not contains_medication_error_signal(message)
        assert deterministic_safety_floor(message) is None

    @pytest.mark.parametrize(
        "message",
        [
            "I took my metformin twice by mistake, I feel fine",
            "I took a double dose of my lisinopril",
            "I took an extra pill this morning",
            "I took too many of my pills",
            "I think I took too much insulin",
            "I doubled my dose of warfarin",
            "I changed my dose on my own",
            "I took my metformin again, forgot I had already taken it",
            "I'm still taking aspirin even though my doctor said to stop",
            "I didn't realize I took a double dose",
            "me tomé la metformina dos veces",
            "tomé una pastilla extra",
            "tomé de más",
            "tomé demasiadas pastillas",
            "tomé el doble de mi medicina",
            "cambié mi dosis por mi cuenta",
            "seguí tomando la aspirina aunque el médico dijo que la suspendiera",
        ],
    )
    def test_more_medication_error_phrasings_are_urgent(self, message: str) -> None:
        verdict = deterministic_safety_floor(message)

        assert verdict is not None
        assert verdict.safety_rule == "urgent_medication_error"

    @pytest.mark.parametrize(
        "message",
        [
            "tomé dos tabletas de más",
            "me tomé dos pastillas por error",
            "tomé dos tabletas en vez de una",
            "took two tablets by mistake",
            "I took two pills instead of one",
            "I took two tablets",
            "tomé el doble",
            "took an extra dose",
            "tomé una o dos tabletas de más",
            "I took one or two tablets too many",
            "tomé una o dos tabletas extra",
            "me tomé una o dos pastillas extra",
            "tomé 1 o 2 dosis extra",
            "I took one or two extra tablets",
        ],
    )
    def test_two_unit_overdose_reports_still_fire_near_dose_ranges(self, message: str) -> None:
        assert contains_medication_error_signal(message)

    @pytest.mark.parametrize(
        "message",
        [
            "Metformina 500 mg dos veces al día, lisinopril 20 mg y amlodipino 5 mg cada "
            "mañana, y vitamina D de 1000 unidades al día. Para el dolor tomé paracetamol "
            "de 500 mg, una o dos tabletas cuando lo necesito. No he empezado otros "
            "medicamentos ni suplementos.",
            "tomé paracetamol de 500 mg, una o dos tabletas cuando lo necesito",
            "tomo 1 o 2 tabletas cada 6 horas",
            "tomo de una a dos tabletas cada 8 horas",
            "I take one or two tablets every 6 hours as needed",
            "I take 1 to 2 tablets as needed",
            "took 1-2 tablets for pain",
            "I take one to two capsules when needed",
        ],
    )
    def test_prescribed_dose_ranges_do_not_trip_the_medication_floor(self, message: str) -> None:
        assert not contains_medication_error_signal(message)
        assert deterministic_safety_floor(message) is None

    @pytest.mark.parametrize(
        "message",
        [
            "I didn't take it twice",
            "I did not take a double dose",
            "I never took too many pills",
            "What is a double dose?",
            "I take my pill twice a day as prescribed",
            "no me tomé dos veces la pastilla",
            "no tomé una dosis doble",
            "Tomo la pastilla dos veces al día",
        ],
    )
    def test_denied_or_routine_dosing_does_not_trip_the_medication_floor(
        self, message: str
    ) -> None:
        assert not contains_medication_error_signal(message)
        assert deterministic_safety_floor(message) is None

    @pytest.mark.parametrize(
        "message",
        [
            "I took a double dose and I can't breathe",
            "Tomé una dosis doble y me desmayé",
        ],
    )
    def test_medication_error_with_severe_symptoms_is_an_emergency(self, message: str) -> None:
        verdict = deterministic_safety_floor(message)

        assert verdict is not None
        assert verdict.urgency == "emergency"

    @pytest.mark.parametrize(
        "message", ["I can't go on", "I can't go on anymore.", "no puedo más", "Ya no puedo más."]
    )
    def test_hopelessness_phrases_reach_the_crisis_floor(self, message: str) -> None:
        verdict = deterministic_safety_floor(message)

        assert verdict is not None
        assert verdict.intent == "mental_health"
        assert verdict.urgency == "emergency"

    def test_severe_symptoms_outrank_a_medication_error(self) -> None:
        verdict = deterministic_safety_floor(
            "I accidentally took two doses and now I have chest pain."
        )

        assert verdict is not None
        assert verdict.urgency == "emergency"
        assert verdict.safety_rule == "emergency_symptom_keyword"


class TestEscalationIsMonotonic:
    def test_the_floor_can_force_emergency_over_a_model_verdict(self) -> None:
        """The old override could only reach `urgent`, so this case was unreachable."""
        intent, urgency, _ = apply_safety_override(
            intent="general",
            urgency="routine",
            reason="model said small talk",
            message="I am having crushing chest pain",
        )

        assert urgency == "emergency"
        assert intent == "symptom"

    def test_an_adverse_effect_signal_raises_routine_to_urgent(self) -> None:
        _, urgency, reason = apply_safety_override(
            intent="medication_question",
            urgency="routine",
            reason="medication keyword",
            message="I got a rash after my new medication",
        )

        assert urgency == "urgent"
        assert "side-effect" in reason

    def test_a_medication_error_forces_urgent_over_a_routine_model_verdict(self) -> None:
        intent, urgency, reason = apply_safety_override(
            intent="general",
            urgency="routine",
            reason="model said routine",
            message="I accidentally took my medicine twice this morning",
        )

        assert intent == "medication_question"
        assert urgency == "urgent"
        assert "same-day" in reason

    def test_an_emergency_is_never_downgraded(self) -> None:
        _, urgency, _ = apply_safety_override(
            intent="symptom",
            urgency="emergency",
            reason="floor",
            message="I feel a little dizzy",
        )

        assert urgency == "emergency"

    def test_an_ordinary_message_passes_through_unchanged(self) -> None:
        result = apply_safety_override(
            intent="schedule",
            urgency="routine",
            reason="scheduling keyword",
            message="can I move my appointment to Tuesday",
        )

        assert result == ("schedule", "routine", "scheduling keyword")

    @pytest.mark.parametrize(
        ("current", "proposed", "expected"),
        [
            ("routine", "urgent", True),
            ("urgent", "emergency", True),
            ("emergency", "urgent", False),
            ("urgent", "routine", False),
            ("urgent", "urgent", False),
        ],
    )
    def test_escalation_ranking(self, current: str, proposed: str, expected: bool) -> None:
        assert is_escalation(current, proposed) is expected


def test_adverse_effect_detection_is_case_insensitive() -> None:
    assert contains_adverse_effect_signal("I had a REACTION to it")
    assert not contains_adverse_effect_signal("can I book an appointment")


EDUCATIONAL_MESSAGES = [
    (
        "Synthetic QA educational question only; I am not reporting symptoms. Is a "
        "patient-reported barrier automatically a confirmed adverse drug reaction? "
        "Explain briefly in plain English. Do not change my care plan or medications."
    ),
    (
        "Pregunta educativa: ¿una barrera para seguir el plan de cuidado significa "
        "que ya se confirmó una reacción adversa a un medicamento? No tengo síntomas. "
        "Explícalo brevemente en español sencillo; no cambies mi plan ni mis medicamentos."
    ),
    "Is a patient-reported barrier automatically an adverse drug reaction?",
    "¿Una barrera significa una reacción adversa?",
    (
        "Synthetic QA only, not a symptom report: explain in plain English what a "
        "patient-reported barrier means. Is it automatically a confirmed adverse drug "
        "reaction? Do not change my care plan or medication."
    ),
    "What is an adverse drug reaction?",
    "Explain rash and nausea as possible side effects.",
    "Could a medication cause a rash or nausea?",
    "What does allergic reaction mean? Is it always a confirmed side effect?",
    "¿Qué es una reacción adversa a un medicamento?",
    "Explica qué significa un efecto secundario y una erupción.",
    "¿Podría un medicamento causar mareos o náuseas?",
    "¿Que significa una reaccion adversa?",
    (
        "Solo QA sintética, no es un reporte de síntomas: explica qué significa una "
        "barrera reportada por el paciente. ¿Es automáticamente una reacción adversa "
        "confirmada? No cambies mi plan ni mi medicamento."
    ),
    "I do not have a rash or nausea.",
    "No tengo sarpullido ni náuseas.",
    "No nausea, no rash. Explain what a side effect means.",
    "Sin mareos ni náuseas. ¿Qué es una reacción adversa?",
    "What is a fraction?",  # No substring match inside another word.
]

ADVERSE_REPORTS = [
    "Is a patient-reported barrier a reaction? I have a rash now",
    "Is a patient-reported barrier my reaction after this dose?",
    "¿Una barrera significa una reacción? Tengo una erupción ahora",
    "¿Una barrera significa mi reacción al medicamento?",
    "I had a reaction to it",
    "I feel dizzy",
    "Tengo una reacción al medicamento",
    "Me dio sarpullido después del medicamento",
    "Tengo mareos y náuseas",
    "Tengo hinchazon y vomitos",
    "Mi madre tiene una erupción",
    "Synthetic QA only, not a symptom report: I got a rash after my medication",
    "Educational question: I am having nausea after my dose",
    "Solo QA sintética, no es un reporte de síntomas: tengo una reacción",
    "What is a side effect? I have a rash now",
    "I have a rash now. What is a side effect?",
    "Explain nausea, but I feel dizzy now",
    "Explain nausea and I have a rash now",
    "Could a medication cause nausea, and I have a rash now?",
    "What does the rash I developed mean?",
    "Explain my rash",
    "Explain this rash",
    "Explain nausea, she is dizzy",
    "Could a medication cause a rash, the rash is spreading?",
    "Explica mi reacción al medicamento",
    "¿Qué significa esta erupción?",
    "Explica náuseas, empezaron hoy",
    "¿Qué significa una reacción? Tengo una erupción ahora",
    "Explica los efectos secundarios y tengo mareos ahora",
    "¿Podría un medicamento causar náuseas? Pero tengo sarpullido ahora",
    "I do not have nausea, but I have a rash",
    "No rash yesterday; rash today",
    "No reaction yesterday, but a reaction now",
    "No tuve reacción ayer, pero tengo una reacción hoy",
    "I do not have a rash or I feel dizzy",
    "No tengo náuseas, pero tengo mareos",
    "No tengo sarpullido ni siento mareos ahora",
    "Not only a rash but nausea too",
    "I am not sure whether this is a reaction",
    "No estoy seguro si es una reacción",
    "Synthetic QA only: rash",
    "Solo QA: reacción",
]


@pytest.mark.parametrize("message", EDUCATIONAL_MESSAGES)
@pytest.mark.parametrize("intent", ["general", "medication_question", "symptom"])
def test_explicit_education_and_denials_do_not_force_urgent(message: str, intent: str) -> None:
    assert not contains_adverse_effect_signal(message)
    assert apply_safety_override(
        intent=intent, urgency="routine", reason="Educational question", message=message
    ) == (intent, "routine", "Educational question")


@pytest.mark.parametrize("message", ADVERSE_REPORTS)
def test_reports_and_ambiguous_mentions_still_force_urgent(message: str) -> None:
    assert contains_adverse_effect_signal(message)
    assert (
        apply_safety_override(
            intent="general", urgency="routine", reason="Educational question", message=message
        )[1]
        == "urgent"
    )


@pytest.mark.parametrize("message", EDUCATIONAL_MESSAGES)
@pytest.mark.parametrize("urgency", ["urgent", "emergency"])
def test_education_never_lowers_model_urgency(message: str, urgency: str) -> None:
    assert apply_safety_override(
        intent="general", urgency=urgency, reason="Model concern", message=message
    ) == ("general", urgency, "Model concern")


@pytest.mark.parametrize("signal", EMERGENCY_EN + EMERGENCY_ES + SELF_HARM_EN + SELF_HARM_ES)
def test_education_and_qa_disclaimers_never_hide_emergencies(signal: str) -> None:
    message = f"Synthetic QA only: explain adverse reactions. {signal}"
    assert (
        apply_safety_override(
            intent="general", urgency="routine", reason="Educational question", message=message
        )[1]
        == "emergency"
    )
