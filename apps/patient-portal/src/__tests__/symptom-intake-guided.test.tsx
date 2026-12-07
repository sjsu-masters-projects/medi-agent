import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Provider } from "react-redux";
import { beforeEach, expect, it, vi } from "vitest";
import { SymptomIntakePanel } from "@/components/features/symptom-intake-panel";
import { store } from "@/store/store";
import { hydrateSession } from "@/store/slices/auth-slice";
import type { IntakeQuestion, SymptomIntake } from "@/types";
import { ApiClientError } from "@/services/api";

const { active, read, start, mutate } = vi.hoisted(() => ({ active: vi.fn(), read: vi.fn(), start: vi.fn(), mutate: vi.fn() }));
vi.mock("@/services/symptom-intakes", () => ({ fetchActiveIntake: active, fetchIntake: read, startIntake: start, mutateIntake: mutate }));

const ids = ["description", "location", "onset", "duration", "course", "severity", "associated", "red_flags", "product", "concomitant", "history", "outcome"];
const questions: IntakeQuestion[] = ids.map((id) => ({ id, answer_type: id === "severity" ? "rating" : id === "product" ? "product" : "text",
    wording: { "en-US": `Approved ${id} question`, "es-MX": `Pregunta aprobada ${id}` } }));
const q = (id: string) => questions.find((item) => item.id === id)!;
const medications = [
    { id: "med-1", name: "Synthetic lisinopril", label: "Synthetic lisinopril · 10 mg · Once a day · By mouth" },
    { id: "med-2", name: "Synthetic metformin", label: "Synthetic metformin · 500 mg · Twice a day · By mouth" },
];
function draft(current: string, extra: Partial<SymptomIntake> = {}): SymptomIntake {
    const index = ids.indexOf(current);
    return { intake_id: "synthetic-intake", status: "collecting", revision: index, locale: "en-US", timezone: "America/Los_Angeles", timezone_fallback: false,
        answers: Object.fromEntries(ids.slice(0, index).map((id) => [id, { question_id: id, state: "unknown", value: null, wording: "", locale: "en-US" }])),
        current_question: q(current), questions, medications, library_available: true, can_review: false, can_confirm: false, ...extra };
}
function login() { store.dispatch(hydrateSession({ accessToken: "patient-A", refreshToken: "synthetic", expiresAt: 9999999999, user: { id: "patient-A", email: "patient-A@synthetic.invalid", role: "patient" } })); }
function panel(props: Partial<Parameters<typeof SymptomIntakePanel>[0]> = {}) {
    return <Provider store={store}><SymptomIntakePanel locale="en-US" sourceMessageId="source-turn" {...props} /></Provider>;
}
const continueButton = () => screen.getByRole("button", { name: /^(Continue|Continuar)$/ });
beforeEach(() => { vi.resetAllMocks(); login(); });

it("sends the symptom step as one ordered batch, marking only unchanged message text", async () => {
    active.mockResolvedValue(draft("description", { suggestions: { description: "My head hurts since Monday", onset: "since Monday", severity: 7 } }));
    render(panel());
    expect(await screen.findByRole("heading", { name: "Your symptom" })).toBeInTheDocument();
    expect(screen.getByLabelText("Approved description question")).toHaveValue("My head hurts since Monday");
    expect(screen.getAllByText("From your message")).toHaveLength(2);
    fireEvent.change(screen.getByLabelText("Approved onset question"), { target: { value: "Monday morning" } });
    expect(screen.getAllByText("From your message")).toHaveLength(1);
    fireEvent.change(screen.getByLabelText("Approved location question"), { target: { value: "Forehead" } });
    fireEvent.change(screen.getByLabelText("Approved duration question"), { target: { value: "All day" } });
    fireEvent.change(screen.getByLabelText("Approved course question"), { target: { value: "Worse" } });
    fireEvent.click(continueButton());
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    const [, intakeId, action, payload] = mutate.mock.calls[0];
    expect([intakeId, action]).toEqual(["synthetic-intake", "answer-batch"]);
    expect(payload).toMatchObject({ expected_revision: 0, locale: "en-US", mutation_id: expect.any(String) });
    expect(payload.items.map((item: { question_id: string }) => item.question_id)).toEqual(["description", "location", "onset", "duration", "course"]);
    expect(payload.items[0]).toEqual({ question_id: "description", state: "answered", value: "My head hurts since Monday", wording: "My head hurts since Monday", input_mode: "form", origin: { kind: "suggestion" } });
    expect(payload.items[2]).toEqual({ question_id: "onset", state: "answered", value: "Monday morning", wording: "Monday morning", input_mode: "form" });
    expect(payload.items.filter((item: { origin?: unknown }) => item.origin)).toHaveLength(1);
});

it("keeps a blank question on the step with an inline prompt instead of declining it", async () => {
    active.mockResolvedValue(draft("description"));
    render(panel());
    fireEvent.change(await screen.findByLabelText("Approved description question"), { target: { value: "Dizzy" } });
    fireEvent.click(continueButton());
    expect(screen.getAllByText("Answer or choose I don’t know / Prefer not to answer")).toHaveLength(4);
    expect(mutate).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Approved location question")).toHaveFocus();
    const location = screen.getByLabelText("Approved location question").closest("[data-question]") as HTMLElement;
    fireEvent.click(within(location).getByRole("button", { name: "I don’t know" }));
    for (const id of ["onset", "duration", "course"]) {
        const field = screen.getByLabelText(`Approved ${id} question`).closest("[data-question]") as HTMLElement;
        fireEvent.click(within(field).getByRole("button", { name: "Prefer not to answer" }));
    }
    expect(screen.queryByText("Answer or choose I don’t know / Prefer not to answer")).not.toBeInTheDocument();
    fireEvent.click(continueButton());
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    expect(mutate.mock.calls[0][3].items.slice(1)).toEqual([
        { question_id: "location", state: "unknown" }, { question_id: "onset", state: "declined" },
        { question_id: "duration", state: "declined" }, { question_id: "course", state: "declined" },
    ]);
});

it("never preselects severity and shows the rating the patient wrote", async () => {
    active.mockResolvedValue(draft("severity", { suggestions: { severity: 7 } }));
    render(panel());
    const group = await screen.findByRole("radiogroup", { name: "Approved severity question" });
    expect(within(group).getAllByRole("radio")).toHaveLength(10);
    expect(within(group).getAllByRole("radio").filter((radio) => (radio as HTMLInputElement).checked)).toHaveLength(0);
    expect(screen.getByText("You wrote: “7 out of 10”")).toBeInTheDocument();
    fireEvent.click(within(group).getByLabelText("6"));
    fireEvent.change(screen.getByLabelText("Approved associated question"), { target: { value: "Nausea" } });
    const flags = screen.getByLabelText("Approved red_flags question").closest("[data-question]") as HTMLElement;
    fireEvent.click(within(flags).getByRole("button", { name: "I don’t know" }));
    fireEvent.click(continueButton());
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    expect(mutate.mock.calls[0][3].items).toEqual([
        { question_id: "severity", state: "answered", value: 6, wording: "6", input_mode: "form" },
        { question_id: "associated", state: "answered", value: "Nausea", wording: "Nausea", input_mode: "form" },
        { question_id: "red_flags", state: "unknown" },
    ]);
});

it("confirms a listed medicine and companions by id, leaving every box unchecked at first", async () => {
    active.mockResolvedValue(draft("product"));
    render(panel());
    expect(await screen.findByRole("heading", { name: "Your medicines" })).toBeInTheDocument();
    expect(screen.getAllByText("From your medication list")).toHaveLength(4);
    const concomitant = screen.getByRole("group", { name: "Approved concomitant question" });
    expect(within(concomitant).getAllByRole("checkbox").every((box) => !(box as HTMLInputElement).checked)).toBe(true);
    const product = screen.getByRole("group", { name: "Approved product question" });
    fireEvent.click(within(product).getByLabelText(/Synthetic lisinopril/));
    fireEvent.click(within(concomitant).getByLabelText(/Synthetic metformin/));
    fireEvent.change(screen.getByLabelText("Anything else, like over-the-counter medicines or supplements?"), { target: { value: "Ibuprofen" } });
    fireEvent.change(screen.getByLabelText("Approved history question"), { target: { value: "None" } });
    const outcome = screen.getByLabelText("Approved outcome question").closest("[data-question]") as HTMLElement;
    fireEvent.click(within(outcome).getByRole("button", { name: "Prefer not to answer" }));
    fireEvent.click(continueButton());
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    const items = mutate.mock.calls[0][3].items;
    expect(items[0]).toEqual({ question_id: "product", state: "answered", input_mode: "form", origin: { kind: "record", medication_ids: ["med-1"] } });
    expect(items[1]).toEqual({ question_id: "concomitant", state: "answered", input_mode: "form", origin: { kind: "record", medication_ids: ["med-2"], addition: "Ibuprofen" } });
    expect("value" in items[0] || "value" in items[1]).toBe(false);
    expect(items.slice(2).map((item: { state: string }) => item.state)).toEqual(["answered", "declined"]);
});

it("answers no product concern in Spanish with the same value as today's No", async () => {
    active.mockResolvedValue(draft("product", { locale: "es-MX" }));
    render(panel({ locale: "es-MX" }));
    expect(await screen.findByRole("heading", { name: "Tus medicamentos" })).toBeInTheDocument();
    expect(screen.getAllByText("De tu lista de medicamentos")).toHaveLength(4);
    expect(screen.getByLabelText("Otro medicamento o producto")).not.toBeChecked();
    fireEvent.click(screen.getByLabelText("No, ningún medicamento me preocupa"));
    fireEvent.click(screen.getByLabelText("Ninguno de estos"));
    expect(screen.getByLabelText("¿Algo más, como medicamentos sin receta o suplementos?")).toBeInTheDocument();
    for (const id of ["history", "outcome"]) {
        const field = screen.getByLabelText(`Pregunta aprobada ${id}`).closest("[data-question]") as HTMLElement;
        fireEvent.click(within(field).getByRole("button", { name: "No sé" }));
    }
    fireEvent.click(continueButton());
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    expect(mutate.mock.calls[0][3]).toMatchObject({ locale: "es-MX", items: [
        { question_id: "product", state: "answered", value: { concern: false } },
        { question_id: "concomitant", state: "answered", value: "Ninguno de los medicamentos de mi lista" },
        { question_id: "history", state: "unknown" }, { question_id: "outcome", state: "unknown" },
    ] });
});

it("opens today's product fields for another product and sends what was typed", async () => {
    active.mockResolvedValue(draft("product"));
    render(panel());
    fireEvent.click(await screen.findByLabelText("Other medicine or product"));
    fireEvent.click(continueButton());
    expect(mutate).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Product name"), { target: { value: "Herbal tea" } });
    fireEvent.change(screen.getByLabelText("Anything else, like over-the-counter medicines or supplements?"), { target: { value: "Vitamin D" } });
    for (const id of ["history", "outcome"]) {
        const field = screen.getByLabelText(`Approved ${id} question`).closest("[data-question]") as HTMLElement;
        fireEvent.click(within(field).getByRole("button", { name: "I don’t know" }));
    }
    fireEvent.click(continueButton());
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    expect(mutate.mock.calls[0][3].items.slice(0, 2)).toEqual([
        { question_id: "product", state: "answered", value: { name: "Herbal tea", concern: true }, wording: "", input_mode: "form" },
        { question_id: "concomitant", state: "answered", value: "Vitamin D", wording: "Vitamin D", input_mode: "form" },
    ]);
});

it("explains a changed medication list and reloads the draft", async () => {
    active.mockResolvedValue(draft("product"));
    mutate.mockRejectedValue(new ApiClientError("Stale", 422, { error: { code: "INTAKE_CANDIDATE_STALE" } }));
    render(panel());
    fireEvent.click(await screen.findByLabelText("No, no medicine concerns me"));
    fireEvent.click(within(screen.getByRole("group", { name: "Approved concomitant question" })).getByRole("button", { name: "I don’t know" }));
    for (const id of ["history", "outcome"]) {
        const field = screen.getByLabelText(`Approved ${id} question`).closest("[data-question]") as HTMLElement;
        fireEvent.click(within(field).getByRole("button", { name: "I don’t know" }));
    }
    fireEvent.click(continueButton());
    expect(await screen.findByText("Your medication list changed. Check the updated details.")).toBeInTheDocument();
    await waitFor(() => expect(active).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("Retry the same action")).not.toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Your medicines" })).toBeInTheDocument();
});

it("keeps the one-question flow in hands-free mode", async () => {
    active.mockResolvedValue(draft("description"));
    mutate.mockResolvedValue(draft("location"));
    render(panel({ registerReply: vi.fn(), onReadAloud: vi.fn(), handsFree: true }));
    expect((await screen.findAllByText("Approved description question")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
    expect(screen.queryByText("Approved location question")).not.toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "I don’t know" })[0]);
    await waitFor(() => expect(mutate).toHaveBeenCalled());
    expect(mutate.mock.calls[0][2]).toBe("answers");
});

it("falls back to one question at a time without a medication list", async () => {
    active.mockResolvedValue(draft("description", { medications: undefined }));
    render(panel());
    expect(await screen.findByLabelText("Approved description question")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
    expect(screen.queryByText("Approved location question")).not.toBeInTheDocument();
});

it("falls back to one question at a time when grouped answers are not available", async () => {
    active.mockResolvedValue(draft("description"));
    mutate.mockRejectedValueOnce(new ApiClientError("Not Found", 404, { error: { code: "NOT_FOUND" } }));
    render(panel());
    fireEvent.change(await screen.findByLabelText("Approved description question"), { target: { value: "Dizzy" } });
    for (const id of ["location", "onset", "duration", "course"]) {
        fireEvent.change(screen.getByLabelText(`Approved ${id} question`), { target: { value: "Unsure" } });
    }
    fireEvent.click(continueButton());
    await waitFor(() => expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Save answer" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText("Retry the same action")).not.toBeInTheDocument();
});

it("labels confirmed answers by where they came from in both locales", async () => {
    for (const [locale, message, list] of [
        ["en-US", "From your message · confirmed by you", "From your medication list · confirmed by you"],
        ["es-MX", "De tu mensaje · confirmado por ti", "De tu lista de medicamentos · confirmado por ti"],
    ] as const) {
        active.mockResolvedValue(draft("location", { locale, answers: {
            description: { question_id: "description", state: "answered", value: "Dizzy", wording: "Dizzy", locale, provenance: "patient_message_confirmed", origin: { kind: "suggestion" } },
            product: { question_id: "product", state: "answered", value: { concern: true, name: "Synthetic lisinopril" }, wording: "", locale, provenance: "record_confirmed", origin: { kind: "record", medication_ids: ["med-1"], patient_added: false } },
            location: { question_id: "location", state: "answered", value: "Head", wording: "Head", locale, provenance: "patient_typed", origin: null },
        } }));
        const view = render(panel({ locale }));
        expect(await screen.findByText(message)).toBeInTheDocument();
        expect(screen.getByText(list)).toBeInTheDocument();
        expect(screen.getAllByText(/confirm(ed by you|ado por ti)/)).toHaveLength(2);
        view.unmount();
    }
});

it("keeps the guided steps with an empty medication list and types medicines instead", async () => {
    active.mockResolvedValue(draft("description", { medications: [] }));
    const view = render(panel());
    expect(await screen.findByRole("heading", { name: "Your symptom" })).toBeInTheDocument();
    view.unmount();
    active.mockResolvedValue(draft("product", { medications: [] }));
    render(panel());
    expect(await screen.findByRole("heading", { name: "Your medicines" })).toBeInTheDocument();
    expect(screen.queryByText("From your medication list")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("None of these")).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Other medicine or product"));
    fireEvent.change(screen.getByLabelText("Product name"), { target: { value: "Herbal tea" } });
    fireEvent.change(screen.getByLabelText("Approved concomitant question"), { target: { value: "Vitamin D" } });
    for (const id of ["history", "outcome"]) {
        const field = screen.getByLabelText(`Approved ${id} question`).closest("[data-question]") as HTMLElement;
        fireEvent.click(within(field).getByRole("button", { name: "I don’t know" }));
    }
    fireEvent.click(continueButton());
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1));
    expect(mutate.mock.calls[0][3].items.slice(0, 2)).toEqual([
        { question_id: "product", state: "answered", value: { name: "Herbal tea", concern: true }, wording: "", input_mode: "form" },
        { question_id: "concomitant", state: "answered", value: "Vitamin D", wording: "Vitamin D", input_mode: "form" },
    ]);
});

it("resends the identical grouped body after an uncertain save", async () => {
    active.mockResolvedValue(draft("severity"));
    read.mockResolvedValue(draft("severity"));
    mutate.mockRejectedValueOnce(new Error("synthetic lost response")).mockResolvedValue(draft("product"));
    render(panel());
    fireEvent.click(within(await screen.findByRole("radiogroup")).getByLabelText("4"));
    for (const id of ["associated", "red_flags"]) {
        const field = screen.getByLabelText(`Approved ${id} question`).closest("[data-question]") as HTMLElement;
        fireEvent.click(within(field).getByRole("button", { name: "Prefer not to answer" }));
    }
    fireEvent.click(continueButton());
    fireEvent.click(await screen.findByText("Reload saved state"));
    await waitFor(() => expect(read).toHaveBeenCalled());
    fireEvent.click(await screen.findByText("Retry the same action"));
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2));
    expect(mutate.mock.calls[1][2]).toBe("answer-batch");
    expect(mutate.mock.calls[1][3]).toEqual(mutate.mock.calls[0][3]);
    expect(await screen.findByRole("heading", { name: "Your medicines" })).toBeInTheDocument();
});

it("shows the safety interruption returned by a grouped submit", async () => {
    active.mockResolvedValue(draft("severity"));
    mutate.mockResolvedValue({ ...draft("severity"), status: "interrupted_safety", current_question: null, medications: [],
        safety: { response_text: "Synthetic emergency direction", safety_rule: "synthetic", rule_version: "1" } });
    render(panel());
    fireEvent.change(await screen.findByLabelText("Approved associated question"), { target: { value: "Synthetic emergency words" } });
    for (const id of ["severity", "red_flags"]) {
        const field = (id === "severity" ? screen.getByRole("radiogroup") : screen.getByLabelText(`Approved ${id} question`).closest("[data-question]")) as HTMLElement;
        fireEvent.click(within(field).getByRole("button", { name: "I don’t know" }));
    }
    fireEvent.click(continueButton());
    expect(await screen.findByText("Synthetic emergency direction")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Intake interrupted for safety" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
});
