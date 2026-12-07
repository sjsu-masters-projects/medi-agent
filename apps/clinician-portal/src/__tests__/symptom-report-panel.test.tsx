import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PatientTimeline } from "@/components/features/patient-timeline";
import { ConfirmedSummary, SymptomReportPanel } from "@/components/features/symptom-report-panel";
import {
    fetchPatientTimeline,
    fetchSymptomReport,
    markSymptomReportReviewed,
    translateSymptomReport,
    type ClinicianSymptomReport,
    type SymptomReportAnswer,
} from "@/services/clinicians";
import { fetchCareTeamOptions } from "@/services/care-team-plans";

vi.mock("@/services/care-team-plans", async (importActual) => ({
    ...(await importActual<typeof import("@/services/care-team-plans")>()),
    fetchCareTeamOptions: vi.fn(),
}));
vi.mock("@/services/clinicians", () => ({
    fetchPatientTimeline: vi.fn(),
    fetchSymptomReport: vi.fn(),
    markSymptomReportReviewed: vi.fn(),
    translateSymptomReport: vi.fn(),
}));

const base: ClinicianSymptomReport = {
    id: "report-1", patient_id: "patient-1", symptom: "Mareo", severity: 6, onset: "Ayer", duration: null,
    body_area: null, confirmed_at: "2026-10-20T17:00:00+00:00", locale: "es-MX", timezone: "America/Los_Angeles",
    status: "shared", handoff: "sent",
    events: [
        { kind: "reported", at: "2026-10-20T17:00:00+00:00", actor_name: null, team_label: null },
        { kind: "shared_with_care_team", at: "2026-10-20T17:00:01+00:00", actor_name: null, team_label: null },
    ],
    answers: [
        { question_id: "severity", label: "Severity (1–10)", state: "answered", display: "6", wording: null, captured_at: null },
        { question_id: "course", label: "How it has changed", state: "unknown", display: "I don’t know", wording: null, captured_at: null },
    ],
    summary: null, flagged_for_adr: false, related_medication_name: null,
    provenance: {
        report_id: "report-1", intake_id: "intake-1", source_message_id: "message-1", session_id: "default",
        schema_version: "symptom-report/1", library_version: "v1", submitted_status: "submitted",
        confirmed_at: "2026-10-20T17:00:00+00:00", language: "es-MX", timezone: "America/Los_Angeles", consent_recorded: true,
    },
    triage: { safety_rule_version: "triage-floor/1", safety_result: "no_existing_rule_matched", escalation_urgency: null, escalation_delivery: null, escalation_at: null },
    your_care_team_ids: ["team-1"], reviews: [], reviewed_by_your_team: false, acting_care_team_id: null,
    already_reviewed: null,
};
const reviewed: ClinicianSymptomReport = {
    ...base, status: "reviewed", already_reviewed: false,
    reviews: [{ care_team_id: "team-1", team_label: "Primary care", reviewed_by_name: "Synthetic Reviewer", reviewed_at: "2026-10-21T01:00:00+00:00", mine: true }],
    reviewed_by_your_team: true, acting_care_team_id: "team-1",
};
const otherTeamOnly: ClinicianSymptomReport = {
    ...base,
    reviews: [{ care_team_id: "team-9", team_label: "Cardiology · Cedar Grove", reviewed_by_name: "Dr. Park", reviewed_at: "2026-10-21T01:00:00+00:00", mine: false }],
};

beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(fetchCareTeamOptions).mockResolvedValue([]);
    vi.mocked(translateSymptomReport).mockResolvedValue({ report_id: "report-1", items: [] });
});

describe("SymptomReportPanel", () => {
    it("shows confirmed answers, safety outcome, provenance and consent", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(base);
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        expect(screen.getByRole("status")).toHaveTextContent("Loading report");
        await screen.findByText("Severity (1–10)");
        expect(screen.getByText("I don’t know")).toBeInTheDocument();
        expect(screen.getByText(/No existing emergency rule matched/)).toBeInTheDocument();
        expect(screen.getByText("message-1")).toBeInTheDocument();
        expect(screen.getByText("Explicit consent recorded at confirmation")).toBeInTheDocument();
        expect(screen.getByText("Not reviewed by your team")).toBeInTheDocument();
        expect(fetchSymptomReport).toHaveBeenCalledWith("patient-1", "report-1");
    });

    it("shows where each answer came from, only when the report records it", async () => {
        const answer = (id: string, provenance: SymptomReportAnswer["provenance"], extra = {}) =>
            ({ question_id: id, label: `Label ${id}`, state: "answered" as const, display: `Value ${id}`, wording: null, captured_at: null, provenance, ...extra });
        vi.mocked(fetchSymptomReport).mockResolvedValue({
            ...base,
            answers: [
                answer("a", "patient_typed"),
                answer("b", "patient_spoken"),
                answer("c", "patient_message_confirmed"),
                answer("d", "record_confirmed", { patient_added: true }),
                answer("e", null),
            ],
        });
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText("Label a");
        expect(screen.getByText("Patient typed")).toBeInTheDocument();
        expect(screen.getByText("Patient spoke (transcribed)")).toBeInTheDocument();
        expect(screen.getByText("From patient's message to Nora, confirmed by patient")).toBeInTheDocument();
        expect(screen.getByText("From medication list, confirmed by patient; patient added more")).toBeInTheDocument();
        expect(screen.getByText("Each answer shows where it came from; every answer was confirmed by the patient.")).toBeInTheDocument();
        expect(screen.getAllByText(/confirmed by patient|Patient typed|Patient spoke/)).toHaveLength(4);
    });

    it("words a product picked from the patient's list as confirmed, and a typed one as unverified", async () => {
        const product = (provenance: SymptomReportAnswer["provenance"]) => ({ question_id: "product", label: "Product", state: "answered" as const, display: "Atorvastatin", wording: null, captured_at: null, provenance });
        vi.mocked(fetchSymptomReport).mockResolvedValue({ ...base, related_medication_name: "Atorvastatin", answers: [product("record_confirmed")] });
        const { unmount } = render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        expect(await screen.findByText("Medicine from patient's list, confirmed by patient: Atorvastatin.")).toBeInTheDocument();
        expect(screen.queryByText(/Unverified until a clinician links it/)).not.toBeInTheDocument();
        unmount();
        vi.mocked(fetchSymptomReport).mockResolvedValue({ ...base, related_medication_name: "Atorvastatin", answers: [product("patient_typed")] });
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        expect(await screen.findByText("Patient-named product: Atorvastatin. Unverified until a clinician links it.")).toBeInTheDocument();
    });

    it("shows no source lines or note for legacy answers", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(base);
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText("Severity (1–10)");
        expect(screen.queryByText(/Each answer shows where it came from/)).not.toBeInTheDocument();
        expect(screen.queryByText(/Patient typed|Patient spoke|confirmed by patient;?$/)).not.toBeInTheDocument();
    });

    it("marks reviewed once even on a double click, then shows it is reviewed by you", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(base);
        let resolve!: (value: ClinicianSymptomReport) => void;
        vi.mocked(markSymptomReportReviewed).mockReturnValue(new Promise((r) => { resolve = r; }));
        const onReviewed = vi.fn();
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} onReviewed={onReviewed} />);
        const button = await screen.findByRole("button", { name: "Mark reviewed" });
        fireEvent.click(button);
        fireEvent.click(button);
        expect(markSymptomReportReviewed).toHaveBeenCalledTimes(1);
        resolve(reviewed);
        await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/Reviewed by you/));
        expect(screen.queryByRole("button", { name: "Mark reviewed" })).not.toBeInTheDocument();
        expect(onReviewed).toHaveBeenCalledTimes(1);
    });

    it("says already reviewed when this team had reviewed", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(base);
        vi.mocked(markSymptomReportReviewed).mockResolvedValue({ ...reviewed, already_reviewed: true });
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        fireEvent.click(await screen.findByRole("button", { name: "Mark reviewed" }));
        await screen.findByText(/Already reviewed by you/);
    });

    it("keeps the report open and offers a retry when review fails", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(base);
        vi.mocked(markSymptomReportReviewed).mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce(reviewed);
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        fireEvent.click(await screen.findByRole("button", { name: "Mark reviewed" }));
        expect(await screen.findByRole("alert")).toHaveTextContent("Nothing was changed");
        fireEvent.click(screen.getByRole("button", { name: "Mark reviewed" }));
        await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/Reviewed by you/));
    });

    it("never concludes anything from a failed load, and a denial shows no report", async () => {
        vi.mocked(fetchSymptomReport).mockRejectedValueOnce(new Error("403")).mockResolvedValueOnce(base);
        render(<SymptomReportPanel patientId="patient-1" reportId="other" onClose={vi.fn()} />);
        await screen.findByText("Unable to load this report");
        expect(screen.queryByRole("button", { name: "Mark reviewed" })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", { name: /try again|retry/i }));
        await waitFor(() => expect(screen.getByText("Severity (1–10)")).toBeInTheDocument());
    });
});

describe("per care team review", () => {
    it("capitalises a team label stored in lower case, such as the care-team role", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue({
            ...otherTeamOnly,
            reviews: [{ ...otherTeamOnly.reviews[0]!, team_label: "provider · Cedar Grove Community Health", reviewed_by_name: "Elena Park" }],
        });
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText(/Also reviewed by Provider · Cedar Grove Community Health · Elena Park/);
    });

    it("shows another team's review without treating this team as reviewed", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(otherTeamOnly);
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText(/Also reviewed by Cardiology · Cedar Grove · Dr. Park/);
        expect(screen.getByText("Not reviewed by your team")).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeEnabled();
    });

    it("sends the chosen care team when the clinician holds several links", async () => {
        const two = { ...base, your_care_team_ids: ["team-1", "team-2"] };
        vi.mocked(fetchCareTeamOptions).mockResolvedValue([
            { care_team_id: "team-1", patient_id: "patient-1", clinician_id: "c", clinic_id: "a", clinic_name: "Cedar Grove", specialty: "Cardiology" },
            { care_team_id: "team-2", patient_id: "patient-1", clinician_id: "c", clinic_id: "b", clinic_name: "Bay Clinic", specialty: "Primary care" },
        ]);
        vi.mocked(fetchSymptomReport).mockResolvedValue(two);
        vi.mocked(markSymptomReportReviewed).mockResolvedValue(reviewed);
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        const select = await screen.findByLabelText(/Care team/);
        const button = screen.getByRole("button", { name: "Mark reviewed" });
        expect(button).toBeDisabled();
        fireEvent.change(select, { target: { value: "team-2" } });
        fireEvent.click(button);
        await waitFor(() => expect(markSymptomReportReviewed).toHaveBeenCalledWith("patient-1", "report-1", "team-2"));
    });

    it("shows the not-sent hand-off outcome truthfully", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue({
            ...base, handoff: "not_sent", status: "not_sent",
            events: [base.events[0]!, { kind: "not_sent_no_care_team", at: base.confirmed_at, actor_name: null, team_label: null }],
        });
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText(/Not sent: the patient had no active care team/);
        expect(screen.queryByText(/Review task and notices sent/)).not.toBeInTheDocument();
    });
});

describe("timeline entry point", () => {
    it("opens the structured report from a symptom timeline event", async () => {
        vi.mocked(fetchPatientTimeline).mockResolvedValue({
            patient_id: "patient-1", retrieved_at: "2026-10-21T12:00:00Z", sources: [],
            events: [{
                id: "e1", domain: "symptom", source_table: "symptom_reports", source_id: "report-1",
                occurred_at: "2026-10-20T17:00:00Z", timestamp_label: "Recorded", title: "Patient-confirmed symptom",
                details: { symptom: "Mareo" }, source_href: "/patients/patient-1?tab=timeline#source-e1",
                destination_href: "/patients/patient-1?tab=symptoms#symptom-report-1",
            }],
        });
        vi.mocked(fetchSymptomReport).mockResolvedValue(base);
        render(<PatientTimeline patientId="patient-1" />);
        fireEvent.click(await screen.findByRole("button", { name: /Open structured report/ }));
        await screen.findByText("Severity (1–10)");
        expect(fetchSymptomReport).toHaveBeenCalledWith("patient-1", "report-1");
    });
});

describe("Spanish report read in English (LOC-003)", () => {
    const spanish: ClinicianSymptomReport = {
        ...base,
        answers: [
            { question_id: "location", label: "Where", state: "answered", display: "Cabeza", wording: null, captured_at: null, provenance: "patient_typed" },
            { question_id: "onset", label: "When it started", state: "answered", display: "Hace dos días", wording: null, captured_at: null },
            { question_id: "severity", label: "Severity (1–10)", state: "answered", display: "6", wording: null, captured_at: null, provenance: "patient_selected" },
        ],
    };

    it("keeps each Spanish answer and shows its labelled English beneath", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(spanish);
        vi.mocked(translateSymptomReport).mockResolvedValue({
            report_id: "report-1",
            items: [
                { key: "symptom", status: "translated", translation: "Dizziness", model_id: "model-x" },
                { key: "location", status: "translated", translation: "Head", model_id: "model-x" },
                { key: "onset", status: "unavailable", translation: null, model_id: null },
            ],
        });
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText("Head");
        expect(screen.getByText("Where")).toBeInTheDocument();
        expect(screen.getByText("Cabeza")).toHaveAttribute("lang", "es-MX");
        expect(screen.getByText("Head")).toHaveAttribute("lang", "en-US");
        expect(screen.getByText("Mareo")).toBeInTheDocument();
        expect(screen.getByText("Dizziness")).toBeInTheDocument();
        expect(screen.getAllByText("Translated from Spanish")).toHaveLength(2);
        expect(screen.getAllByRole("button", { name: /About this translation/ })).toHaveLength(2);
        expect(screen.getByText("Hace dos días")).toBeInTheDocument();
        expect(screen.getByText("Translation unavailable; the original Spanish is shown.")).toBeInTheDocument();
        expect(screen.getByText("Severity (1–10)")).toBeInTheDocument();
        expect(screen.getByText("Patient selected")).toBeInTheDocument();
        expect(translateSymptomReport).toHaveBeenCalledWith("patient-1", "report-1");
    });

    it("says it is translating, and keeps the original when the request fails", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue(spanish);
        let reject!: (error: Error) => void;
        vi.mocked(translateSymptomReport).mockReturnValue(new Promise((_resolve, fail) => { reject = fail; }));
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText("Translating…");
        expect(screen.getByText("Cabeza")).toBeInTheDocument();
        reject(new Error("down"));
        await screen.findByText("Translation unavailable; the original Spanish is shown.");
        expect(screen.getByText("Cabeza")).toBeInTheDocument();
        expect(screen.queryByText("Translating…")).not.toBeInTheDocument();
    });

    it("never asks to translate an English report", async () => {
        vi.mocked(fetchSymptomReport).mockResolvedValue({ ...base, locale: "en-US" });
        render(<SymptomReportPanel patientId="patient-1" reportId="report-1" onClose={vi.fn()} />);
        await screen.findByText("Severity (1–10)");
        expect(translateSymptomReport).not.toHaveBeenCalled();
        expect(screen.queryByText(/Translat/)).not.toBeInTheDocument();
    });

    it("translates the card summary only when it is opened, and never an English one", async () => {
        vi.mocked(translateSymptomReport).mockResolvedValue({
            report_id: "report-1",
            items: [{ key: "summary", status: "translated", translation: "What happened? My head hurts", model_id: null }],
        });
        const { container } = render(<ConfirmedSummary patientId="patient-1" reportId="report-1" summary="¿Qué pasó? Me duele la cabeza" />);
        expect(translateSymptomReport).not.toHaveBeenCalled();
        const details = container.querySelector("details")!;
        details.open = true;
        fireEvent(details, new Event("toggle"));
        await screen.findByText("What happened? My head hurts");
        expect(screen.getByText("¿Qué pasó? Me duele la cabeza")).toBeInTheDocument();
        expect(screen.getByText("Translated from Spanish")).toBeInTheDocument();

        vi.mocked(translateSymptomReport).mockClear();
        const english = render(<ConfirmedSummary patientId="patient-1" reportId="report-2" summary="What happened? My head hurts" />);
        const closed = english.container.querySelector("details")!;
        closed.open = true;
        fireEvent(closed, new Event("toggle"));
        expect(translateSymptomReport).not.toHaveBeenCalled();
    });
});
