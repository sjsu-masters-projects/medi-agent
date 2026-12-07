import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TodayPage from "@/app/(app)/today/page";
import { TodayTaskRow } from "@/components/features/today-presentation";
import { getTodayCopy } from "@/content/today-copy";
import { FeedTaskStatus, FeedTaskType, type FeedTask } from "@/types";
const destination = vi.hoisted(() => ({ params: new URLSearchParams() }));
vi.mock("next/navigation", () => ({ useSearchParams: () => destination.params }));
vi.mock("@/components/features/approved-plan-details", () => ({ ApprovedPlanDetails: ({ locale }: { locale: string }) => <p>Approved snapshot {locale}</p> }));

const { markComplete, reportBarrier, refreshFeed, useFeedData, usePatientProfile, pending } = vi.hoisted(() => ({
    pending: { count: 0, loaded: true },
    markComplete: vi.fn(),
    reportBarrier: vi.fn(),
    refreshFeed: vi.fn(),
    useFeedData: vi.fn(),
    usePatientProfile: vi.fn(),
}));

vi.mock("@/hooks/use-feed-data", () => ({
    useFeedData,
}));

vi.mock("@/hooks/use-patient-profile", () => ({
    usePatientProfile,
}));

// The ADR follow-up entry row reads Redux and the network; tests set the pending count directly.
vi.mock("@/hooks/use-pending-adr-follow-ups", () => ({
    usePendingADRFollowUps: () => ({ count: pending.count, loaded: pending.loaded }),
}));
vi.mock("@/hooks/use-medication-questions", () => ({ useMedicationQuestions: () => ({ items: [], loaded: true, refresh: () => {} }) }));

function mockFeedData(overrides: Partial<ReturnType<typeof baseFeedData>> = {}) {
    useFeedData.mockReturnValue({ ...baseFeedData(), ...overrides });
}

function baseFeedData() {
    return {
        adherenceStats: {
            currentStreakDays: 4,
            overallScore: 0.5,
        },
        error: null as string | null,
        loading: false,
        markComplete,
        reportBarrier,
        actionError: null as string | null,
        submitting: false,
        refreshFeed,
        summary: {
            completed: 1,
            total: 2,
        },
        tasks: [] as FeedTask[],
    };
}

describe("TodayPage", () => {
    afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });
    beforeEach(() => {
        destination.params = new URLSearchParams();
        markComplete.mockReset();
        reportBarrier.mockReset();
        refreshFeed.mockReset();
        useFeedData.mockReset();
        usePatientProfile.mockReset();
        usePatientProfile.mockReturnValue(null);
        pending.count = 0;
        pending.loaded = true;
    });

    it("opens the exact authorized activity from its canonical UUID, without changing completion", async () => {
        destination.params = new URLSearchParams("activity=exact-activity");
        const task = { id: "obligation:exact-activity:unscheduled", targetId: "exact-activity", type: FeedTaskType.OBLIGATION, name: "Exact approved activity", status: FeedTaskStatus.PENDING } as FeedTask;
        mockFeedData({ tasks: [task, { ...task, id: "other", targetId: "other", name: "Other activity" }] });
        render(<TodayPage />);
        const dialog = await screen.findByRole("dialog");
        expect(within(dialog).getByText("Exact approved activity")).toBeInTheDocument();
        expect(within(dialog).queryByText("Other activity")).not.toBeInTheDocument();
        expect(markComplete).not.toHaveBeenCalled();
    });

    it("shows unavailable for a non-scheduled activity and never selects the next task instead", () => {
        destination.params = new URLSearchParams("activity=not-today");
        mockFeedData({ tasks: [{ id: "other", targetId: "other", type: FeedTaskType.OBLIGATION, name: "Other activity", status: FeedTaskStatus.PENDING } as FeedTask] });
        render(<TodayPage />);
        expect(screen.getByText("This activity is unavailable today. Refresh your activities.")).toBeInTheDocument();
        expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    it("opens approved-plan details even on a day with no scheduled activities", () => {
        destination.params = new URLSearchParams("view=care-plan");
        mockFeedData();
        render(<TodayPage />);
        expect(within(screen.getByRole("dialog")).getByText("Approved snapshot en-US")).toBeInTheDocument();
    });

    it("shows all today's occurrences of the exact activity without selecting an unrelated activity", async () => {
        destination.params = new URLSearchParams("activity=twice-daily");
        const task = { targetId: "twice-daily", type: FeedTaskType.MEDICATION, name: "Exact medication", status: FeedTaskStatus.PENDING } as FeedTask;
        mockFeedData({ tasks: [{ ...task, id: "morning", scheduledTime: "08:00" }, { ...task, id: "evening", scheduledTime: "20:00" }, { ...task, id: "unrelated", targetId: "other", name: "Unrelated medication" }] });
        render(<TodayPage />);
        const dialog = await screen.findByRole("dialog");
        expect(within(dialog).getAllByText("Exact medication")).toHaveLength(2);
        expect(within(dialog).queryByText("Unrelated medication")).not.toBeInTheDocument();
        expect(markComplete).not.toHaveBeenCalled();
    });

    it("localizes Spanish chrome and uses the saved timezone at a UTC day boundary", () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date("2026-10-10T01:00:00Z"));
        usePatientProfile.mockReturnValue({ firstName: "Morgan", preferredLanguage: "es-MX", timezone: "America/Los_Angeles" });
        mockFeedData();
        render(<TodayPage />);
        expect(useFeedData).toHaveBeenCalledWith("es-MX");
        expect(screen.getByRole("heading", { name: "Hola, Morgan" })).toBeInTheDocument();
        expect(screen.getByText("viernes, 9 de octubre")).toBeInTheDocument();
        expect(screen.getByRole("region", { name: "Progreso diario" })).toBeInTheDocument();
        expect(screen.getByText("1 de 2 tareas completadas")).toBeInTheDocument();
        expect(screen.getByText("Racha de 4 días")).toBeInTheDocument();
        expect(screen.getByRole("heading", { name: "Actividades de hoy" })).toBeInTheDocument();
        expect(screen.getByText("No hay actividades programadas")).toBeInTheDocument();
        expect(screen.getByRole("link", { name: /Reportar un síntoma/ })).toHaveAttribute("href", "/chat");
    });

    it("uses UTC for an invalid saved timezone and keeps errors and retry localized", () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date("2026-10-10T01:00:00Z"));
        usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX", timezone: "Invalid/Zone" });
        mockFeedData({ error: "Internal English server detail" });
        render(<TodayPage />);
        expect(screen.getByText("sábado, 10 de octubre")).toBeInTheDocument();
        expect(screen.getByText("No se pudieron cargar las actividades")).toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", { name: "Intentar de nuevo" }));
        expect(refreshFeed).toHaveBeenCalledOnce();
        expect(screen.queryByText("Try again")).not.toBeInTheDocument();
        expect(screen.queryByText("Internal English server detail")).not.toBeInTheDocument();
        expect(screen.getByText("Actualiza tus actividades e intenta de nuevo.")).toBeInTheDocument();
    });

    it("localizes reminder and plan labels while retaining clinical wording and completion semantics", async () => {
        usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX", timezone: "America/Los_Angeles" });
        const task = { id: "synthetic", targetId: "synthetic-activity", type: FeedTaskType.OBLIGATION, name: "Source title", description: "Keep this source instruction unchanged.", frequency: "Every Monday", status: FeedTaskStatus.PENDING, requiresScheduleConfiguration: true, carePlan: { category: "follow_up", versionNumber: 3 } } as FeedTask;
        mockFeedData({ tasks: [task] });
        render(<TodayPage />);
        expect(screen.getByRole("link", { name: "Configurar horario del recordatorio" })).toHaveAttribute("href", "/reminders");
        expect(screen.getByText("Configurar horario del recordatorio")).toBeInTheDocument();
        expect(screen.getByText("Aprobado por tu equipo de atención")).toBeInTheDocument();
        expect(screen.getByText("Detalles del plan de atención")).toBeInTheDocument();
        expect(screen.getByText(task.name)).toBeInTheDocument();
        expect(screen.getByText(task.description!)).toBeInTheDocument();
        expect(screen.getByText(task.frequency!)).toBeInTheDocument();
        await act(async () => fireEvent.click(screen.getByRole("button", { name: "Marcar como completada" })));
        expect(markComplete).toHaveBeenCalledWith(task);
        fireEvent.click(screen.getByRole("button", { name: "Detalles del plan de atención" }));
        expect(screen.getByText("Seguimiento · Versión 3")).toBeInTheDocument();
    });

    it.each([
        ["side_effects", "Efectos secundarios"], ["cost", "Costo"], ["access", "Acceso"],
        ["schedule", "Horario"], ["confusion", "Confusión"], ["other", "Enviar al equipo de atención"],
    ])("submits the original %s barrier code from Spanish controls and retains failed notes", async (code, label) => {
        usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX" });
        reportBarrier.mockResolvedValue(false);
        const task = { id: "synthetic", name: "Source activity", type: FeedTaskType.OBLIGATION, status: FeedTaskStatus.PENDING } as FeedTask;
        mockFeedData({ tasks: [task], actionError: "No pudimos confirmar que se guardó tu respuesta." });
        render(<TodayPage />);
        fireEvent.click(screen.getByRole("button", { name: "No pude hacer esto" }));
        expect(screen.getByRole("button", { name: "Cerrar ventana" })).toBeInTheDocument();
        expect(screen.getByLabelText("Otro (describe el motivo)")).toBeInTheDocument();
        fireEvent.change(screen.getByRole("textbox"), { target: { value: "Synthetic note" } });
        fireEvent.click(screen.getByRole("button", { name: label }));
        await waitFor(() => expect(reportBarrier).toHaveBeenCalledWith(task, code, "Synthetic note"));
        expect(screen.getByRole("textbox")).toHaveValue("Synthetic note");
        expect(screen.getByRole("alert")).toHaveTextContent("No pudimos confirmar");
        fireEvent.click(screen.getByRole("button", { name: "Cerrar ventana" }));
        expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    });

    it("keeps a Spanish future dose upcoming without completion controls", () => {
        usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX" });
        mockFeedData({ tasks: [{ id: "synthetic", name: "Source medication 500 mg", type: FeedTaskType.MEDICATION, status: FeedTaskStatus.PENDING, scheduledTime: "18:00", scheduledAt: new Date(Date.now() + 3_600_000).toISOString() } as FeedTask] });
        render(<TodayPage />);
        expect(within(screen.getByRole("list")).getByText("Próxima")).toBeInTheDocument();
        expect(screen.queryByText("Para ahora")).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Marcar como tomado" })).not.toBeInTheDocument();
    });

    it.each([
        ["medication", "medicamento"], ["nutrition", "nutrición"], ["movement", "movimiento"],
        ["hydration", "hidratación"], ["monitoring", "monitoreo"], ["follow_up", "seguimiento"],
        ["other", "otra actividad"], ["unknown", "Actividad de atención"],
    ])("localizes the %s approved category", (category, label) => {
        usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX" });
        mockFeedData({ tasks: [{ id: "synthetic", name: "Source activity", type: FeedTaskType.OBLIGATION, status: FeedTaskStatus.PENDING, carePlan: { category, versionNumber: 1 } } as FeedTask] });
        render(<TodayPage />);
        fireEvent.click(screen.getByRole("button", { name: "Detalles del plan de atención" }));
        const sheet = screen.getByRole("dialog");
        expect(within(sheet).getAllByText("Aprobado por tu equipo de atención")).toHaveLength(1);
        expect(within(sheet).getByText(`${label.charAt(0).toUpperCase()}${label.slice(1)} · Versión 1`)).toBeInTheDocument();
    });

    it("localizes due-now clock and saving copy while keeping controls disabled during submission", () => {
        usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX" });
        const task = { id: "synthetic", name: "Source medication 500 mg", type: FeedTaskType.MEDICATION, status: FeedTaskStatus.PENDING, scheduledTime: "08:00", scheduledAt: new Date(Date.now() - 60_000).toISOString() } as FeedTask;
        mockFeedData({ tasks: [task] });
        const { rerender } = render(<TodayPage />);
        expect(screen.getByText(/^8:00/)).toBeInTheDocument();
        expect(screen.getByText("Para ahora")).toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", { name: "No pude hacer esto" }));
        mockFeedData({ tasks: [task], submitting: true });
        rerender(<TodayPage />);
        expect(screen.getByRole("button", { name: "Guardando…" })).toBeDisabled();
        expect(screen.getByRole("button", { name: "Efectos secundarios" })).toBeDisabled();
        expect(screen.getByRole("button", { name: "Marcar como tomado" })).toBeDisabled();
        fireEvent.click(screen.getByRole("button", { name: "Cerrar ventana" }));
        expect(screen.getByRole("textbox")).toBeInTheDocument();
    });

    it("uses the logged-in patient profile for the greeting and avatar", () => {
        usePatientProfile.mockReturnValue({ firstName: "Vatsal" });
        mockFeedData({ tasks: [] });

        render(<TodayPage />);

        expect(screen.getByRole("heading", { name: "Hi, Vatsal" })).toBeInTheDocument();
        expect(screen.getByText("V")).toBeInTheDocument();
    });

    it("renders a safe zero percent when adherence is not finite", () => {
        mockFeedData({
            summary: { completed: 0, total: 0 },
            adherenceStats: {
                currentStreakDays: 0,
                overallScore: Number.NaN,
            },
        });

        render(<TodayPage />);

        expect(screen.getByText("0 of 0 tasks completed")).toBeInTheDocument();
        expect(screen.getByTestId("today-progress-segments").children).toHaveLength(0);
        expect(screen.queryByText("NaN%")).not.toBeInTheDocument();
    });

    it("renders a calm loading state while the first feed load is pending", () => {
        mockFeedData({ loading: true, tasks: [] });

        const { container } = render(<TodayPage />);

        expect(container.querySelectorAll(".ma-skeleton")).toHaveLength(4);
        expect(screen.queryByText(/Today's schedule/i)).not.toBeInTheDocument();
    });

    it("shows an empty state when no care-plan tasks are scheduled", () => {
        mockFeedData({ tasks: [] });

        render(<TodayPage />);

        expect(screen.getByText(/Nothing scheduled/i)).toBeInTheDocument();
        expect(screen.getByText(/clinicians have not assigned anything/i)).toBeInTheDocument();
    });

    it("highlights due-now work and lets patients complete it", async () => {
        const task = {
            description: "Take with water",
            frequency: "daily",
            id: "task-1",
            name: "Lisinopril 10mg",
            provider: {
                clinicName: "City Health",
                id: "provider-1",
                name: "Dr. Chen",
                specialty: "Primary care",
            },
            carePlan: {
                category: "monitoring",
                versionNumber: 2,
            },
            requiresScheduleConfiguration: false,
            scheduledTime: "08:00",
            scheduledAt: new Date(Date.now() - 60_000).toISOString(),
            status: FeedTaskStatus.PENDING,
            targetId: "medication-1",
            type: FeedTaskType.MEDICATION,
        };
        mockFeedData({ tasks: [task] });

        render(<TodayPage />);

        expect(screen.getByText(/^8:00\sAM$/i)).toBeInTheDocument();
        expect(screen.getByText("Due now")).toBeInTheDocument();
        expect(screen.getByText(/Lisinopril/i)).toBeInTheDocument();
        expect(screen.queryByText("Care-team approved • monitoring")).not.toBeInTheDocument();
        expect(screen.getByText("Care plan approved by Dr. Chen")).toBeInTheDocument();
        expect(screen.queryByText("Prescribed by Dr. Chen")).not.toBeInTheDocument();

        await act(async () => fireEvent.click(screen.getByRole("button", { name: /mark as taken/i })));
        expect(markComplete).toHaveBeenCalledWith(task);
        fireEvent.click(screen.getByRole("button", { name: "Care plan details" }));
        expect(screen.getByText(/ · Version 2$/)).toBeInTheDocument();
        // One approval line per card, not three.
        expect(screen.queryByText(/This activity is part of your approved care plan/)).not.toBeInTheDocument();
    });

    it("keeps a future scheduled dose upcoming instead of due now", () => {
        mockFeedData({ tasks: [{
            id: "future-dose", targetId: "med-1", type: FeedTaskType.MEDICATION,
            name: "Metformin 500 mg", description: "With dinner", frequency: "twice daily",
            scheduledTime: "18:00", scheduledAt: new Date(Date.now() + 3_600_000).toISOString(),
            status: FeedTaskStatus.PENDING,
        }] });
        render(<TodayPage />);
        expect(screen.queryByText("Due now")).not.toBeInTheDocument();
        expect(screen.queryByText(/• Now/)).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: /Mark as Taken/i })).not.toBeInTheDocument();
    });

    it.each([false, true])("only animates a confirmed completion (saved: %s)", async (saved) => {
        vi.useFakeTimers();
        const task = { id: "animation-task", targetId: "activity", type: FeedTaskType.OBLIGATION,
            name: "Drink water", status: FeedTaskStatus.PENDING } as FeedTask;
        markComplete.mockResolvedValue(saved);
        mockFeedData({ tasks: [task] });
        render(<TodayPage />);
        const hero = screen.getByRole("article");
        await act(async () => fireEvent.click(screen.getByRole("button", { name: "Mark as Done" })));
        expect(hero).toHaveAttribute("data-completion-phase", saved ? "checked" : "idle");
        if (saved) {
            expect(screen.getByRole("button", { name: "Mark as Done" })).toBeDisabled();
            act(() => vi.advanceTimersByTime(160));
            expect(hero).toHaveAttribute("data-completion-phase", "leaving");
            act(() => vi.advanceTimersByTime(160));
            expect(hero).toHaveAttribute("data-completion-phase", "idle");
        }
        expect(screen.getByRole("button", { name: "Mark as Done" })).toBeEnabled();
        expect(markComplete).toHaveBeenCalledOnce();
    });

    it("does not animate confirmed completion when reduced motion is requested", async () => {
        vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true })));
        markComplete.mockResolvedValue(true);
        mockFeedData({ tasks: [{ id: "reduced-motion", targetId: "activity", type: FeedTaskType.OBLIGATION,
            name: "Drink water", status: FeedTaskStatus.PENDING } as FeedTask] });
        render(<TodayPage />);
        await act(async () => fireEvent.click(screen.getByRole("button", { name: "Mark as Done" })));
        expect(screen.getByRole("article")).toHaveAttribute("data-completion-phase", "idle");
        expect(screen.getByRole("button", { name: "Mark as Done" })).toBeEnabled();
    });

    it("surfaces reminder schedule gaps with a direct setup link", () => {
        mockFeedData({
            tasks: [
                {
                    description: "Walk for 10 minutes",
                    frequency: "daily walk",
                    id: "task-2",
                    name: "Short walk",
                    requiresScheduleConfiguration: true,
                    scheduledTime: undefined,
                    status: FeedTaskStatus.PENDING,
                    targetId: "obligation-1",
                    type: FeedTaskType.OBLIGATION,
                },
            ],
        });

        render(<TodayPage />);

        const setupLink = screen.getByRole("link", { name: /^set reminder time$/i });
        expect(setupLink).toHaveAttribute("href", "/reminders");
        expect(screen.getByText(/^Set reminder time$/i)).toBeInTheDocument();
    });

    it.each(["en-US", "es-MX"] as const)("keeps agenda reminder targets at least 44px in %s", (locale) => {
        const task = { id: "synthetic", targetId: "synthetic", name: "Synthetic task", type: FeedTaskType.OBLIGATION,
            status: FeedTaskStatus.PENDING, requiresScheduleConfiguration: true } as FeedTask;
        const copy = getTodayCopy(locale);
        render(<TodayTaskRow task={task} copy={copy} status="active" timeLabel="" disabled={false} onDetails={vi.fn()} onComplete={vi.fn()} />);
        const link = screen.getByRole("link", { name: copy.setTime });
        expect(link).toHaveAttribute("href", "/reminders");
        expect(link).toHaveClass("min-h-11");
    });

    it("renders obligations without a frequency", () => {
        const incompleteObligation = {
            description: "Record a blood-pressure reading",
            id: "task-3",
            name: "Blood pressure check",
            requiresScheduleConfiguration: false,
            scheduledTime: undefined,
            status: FeedTaskStatus.PENDING,
            targetId: "obligation-2",
            type: FeedTaskType.OBLIGATION,
        } as unknown as FeedTask;
        mockFeedData({
            tasks: [incompleteObligation],
        });

        render(<TodayPage />);

        expect(screen.getByText("Blood pressure check")).toBeInTheDocument();
        expect(screen.getByText("Record a blood-pressure reading")).toBeInTheDocument();
        expect(screen.getByText("Any time")).toBeInTheDocument();
    });

    it("uses today's completion count rather than the 30-day score", () => {
        mockFeedData({ summary: { completed: 1, total: 4 }, adherenceStats: { currentStreakDays: 0, overallScore: 0.9 } });
        render(<TodayPage />);
        expect(screen.getByText("1 of 4 tasks completed")).toBeInTheDocument();
        expect(screen.queryByText("90%")).not.toBeInTheDocument();
    });

    it("shows a saved barrier as reported, not upcoming", () => {
        mockFeedData({ tasks: [{ id: "task-4", name: "Walk", status: FeedTaskStatus.SKIPPED, type: FeedTaskType.OBLIGATION } as FeedTask] });
        render(<TodayPage />);
        expect(screen.getByText("Barrier reported")).toBeInTheDocument();
        expect(screen.queryByText("upcoming")).not.toBeInTheDocument();
    });

    it("keeps the barrier modal and note open when saving fails", async () => {
        reportBarrier.mockResolvedValue(false);
        const task = { id: "task-4", name: "Walk", status: FeedTaskStatus.PENDING, type: FeedTaskType.OBLIGATION } as FeedTask;
        mockFeedData({ tasks: [task] });
        render(<TodayPage />);
        fireEvent.click(screen.getByRole("button", { name: "I couldn't do this" }));
        fireEvent.change(screen.getByRole("textbox"), { target: { value: "Synthetic QA barrier" } });
        fireEvent.click(screen.getByRole("button", { name: "Send to care team" }));
        await waitFor(() => expect(reportBarrier).toHaveBeenCalledWith(task, "other", "Synthetic QA barrier"));
        expect(screen.getByRole("textbox")).toHaveValue("Synthetic QA barrier");
    });

    describe("As needed section", () => {
        const daily = { id: "daily", targetId: "daily", type: FeedTaskType.MEDICATION, name: "Metformin 500 mg", frequency: "Twice daily", status: FeedTaskStatus.PENDING } as FeedTask;
        const prn = { id: "medication:prn:unscheduled", targetId: "prn", type: FeedTaskType.MEDICATION, name: "Acetaminophen 500 mg", frequency: "Every 6 hours as needed for pain", asNeeded: true, status: FeedTaskStatus.PENDING, provider: { name: "Dr. Rivera" } } as FeedTask;

        it("lists an as-needed task apart: not Next up, not in the schedule, not counted", () => {
            mockFeedData({ tasks: [prn, daily], summary: { completed: 0, total: 2 } });
            render(<TodayPage />);
            const nextUp = screen.getByRole("article", { name: "Next up" });
            expect(within(nextUp).getByText("Metformin 500 mg")).toBeInTheDocument();
            expect(screen.getByText("0 of 1 tasks completed")).toBeInTheDocument();
            const section = screen.getByRole("region", { name: "As needed" });
            expect(within(section).getByText("Acetaminophen 500 mg")).toBeInTheDocument();
            expect(within(section).getByText("Every 6 hours as needed for pain")).toBeInTheDocument();
            expect(within(section).getByText("Prescribed by Dr. Rivera")).toBeInTheDocument();
            expect(within(section).getByText("Take only when you need it. These don't count toward today's tasks.")).toBeInTheDocument();
            expect(within(section).queryByText("I couldn't do this")).not.toBeInTheDocument();
            expect(screen.getAllByText("Acetaminophen 500 mg")).toHaveLength(1);
        });

        it("Log a dose uses the same logging function as Mark as Taken, with the as-needed task", async () => {
            markComplete.mockResolvedValue(true);
            mockFeedData({ tasks: [prn], summary: { completed: 0, total: 1 } });
            render(<TodayPage />);
            expect(screen.queryByRole("article", { name: "Next up" })).not.toBeInTheDocument();
            fireEvent.click(within(screen.getByRole("region", { name: "As needed" })).getByRole("button", { name: "Log a dose" }));
            await waitFor(() => expect(markComplete).toHaveBeenCalledOnce());
            expect(markComplete).toHaveBeenCalledWith(prn);
        });

        it("shows only Log a dose in the details sheet", async () => {
            mockFeedData({ tasks: [prn], summary: { completed: 0, total: 1 } });
            render(<TodayPage />);
            fireEvent.click(screen.getByRole("button", { name: "Care plan details: Acetaminophen 500 mg" }));
            const dialog = await screen.findByRole("dialog");
            expect(within(dialog).getByRole("button", { name: "Log a dose" })).toBeInTheDocument();
            expect(within(dialog).queryByRole("button", { name: "Mark as Taken" })).not.toBeInTheDocument();
            expect(within(dialog).queryByRole("button", { name: "I couldn't do this" })).not.toBeInTheDocument();
        });

        it("shows the last logged time in the saved time zone and keeps the button", () => {
            usePatientProfile.mockReturnValue({ preferredLanguage: "en-US", timezone: "America/Los_Angeles" });
            mockFeedData({ tasks: [{ ...prn, status: FeedTaskStatus.COMPLETED, completedAt: "2026-10-10T16:30:00Z" }], summary: { completed: 1, total: 1 } });
            render(<TodayPage />);
            const section = screen.getByRole("region", { name: "As needed" });
            expect(within(section).getByText("Last logged at 9:30 AM")).toBeInTheDocument();
            expect(within(section).getByRole("button", { name: "Log a dose" })).toBeEnabled();
            expect(screen.queryByText(/tasks completed/)).not.toBeInTheDocument();
            expect(screen.queryByRole("article", { name: "Next up" })).not.toBeInTheDocument();
            expect(screen.getByText("Nothing scheduled")).toBeInTheDocument();
        });

        it("renders no section without as-needed tasks, and treats an as-needed activity the same", () => {
            mockFeedData({ tasks: [daily], summary: { completed: 0, total: 1 } });
            const first = render(<TodayPage />);
            expect(screen.queryByRole("region", { name: "As needed" })).not.toBeInTheDocument();
            first.unmount();
            mockFeedData({ tasks: [{ ...prn, type: FeedTaskType.OBLIGATION, provider: undefined }], summary: { completed: 0, total: 1 } });
            render(<TodayPage />);
            expect(within(screen.getByRole("region", { name: "As needed" })).getByRole("button", { name: "Log a dose" })).toBeInTheDocument();
        });

        it("renders the Spanish labels", () => {
            usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX", timezone: "America/Los_Angeles" });
            mockFeedData({ tasks: [{ ...prn, status: FeedTaskStatus.COMPLETED, completedAt: "2026-10-10T16:30:00Z" }], summary: { completed: 1, total: 1 } });
            render(<TodayPage />);
            const section = screen.getByRole("region", { name: "Según sea necesario" });
            expect(within(section).getByText("Tómalo solo cuando lo necesites. No cuenta para las actividades de hoy.")).toBeInTheDocument();
            expect(within(section).getByRole("button", { name: "Registrar una dosis" })).toBeInTheDocument();
            expect(within(section).getByText(/Último registro a las 9:30/)).toBeInTheDocument();
        });
    });

    describe("Keep in mind section", () => {
        const daily = { id: "daily", targetId: "daily", type: FeedTaskType.MEDICATION, name: "Metformin 500 mg", frequency: "Twice daily", status: FeedTaskStatus.PENDING } as FeedTask;
        const avoid = { id: "obligation:avoid:unscheduled", targetId: "avoid", type: FeedTaskType.OBLIGATION, name: "Avoid ibuprofen and naproxen", frequency: "Always", standingInstruction: true, status: FeedTaskStatus.PENDING, provider: { name: "Dr. Rivera" } } as FeedTask;

        it("lists an ongoing instruction apart, with nothing to check off and no count", () => {
            mockFeedData({ tasks: [avoid, daily], summary: { completed: 0, total: 2 } });
            render(<TodayPage />);
            expect(within(screen.getByRole("article", { name: "Next up" })).getByText("Metformin 500 mg")).toBeInTheDocument();
            expect(screen.getByText("0 of 1 tasks completed")).toBeInTheDocument();
            const section = screen.getByRole("region", { name: "Keep in mind" });
            expect(within(section).getByText("Avoid ibuprofen and naproxen")).toBeInTheDocument();
            expect(within(section).getByText("Always")).toBeInTheDocument();
            expect(within(section).getByText("Ongoing instructions from your care team. Nothing to check off.")).toBeInTheDocument();
            expect(within(section).queryByRole("button", { name: /Mark as|Log a dose/ })).not.toBeInTheDocument();
            expect(screen.getAllByText("Avoid ibuprofen and naproxen")).toHaveLength(1);
        });

        it("shows no actions in the details sheet", async () => {
            mockFeedData({ tasks: [avoid], summary: { completed: 0, total: 1 } });
            render(<TodayPage />);
            expect(screen.queryByText(/tasks completed/)).not.toBeInTheDocument();
            fireEvent.click(screen.getByRole("button", { name: "Care plan details: Avoid ibuprofen and naproxen" }));
            const dialog = await screen.findByRole("dialog");
            expect(within(dialog).queryByRole("button", { name: /Mark as|Log a dose|I couldn't do this/ })).not.toBeInTheDocument();
        });

        it("renders the Spanish labels, and no section without ongoing instructions", () => {
            mockFeedData({ tasks: [daily], summary: { completed: 0, total: 1 } });
            const first = render(<TodayPage />);
            expect(screen.queryByRole("region", { name: "Keep in mind" })).not.toBeInTheDocument();
            first.unmount();
            usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX", timezone: "America/Los_Angeles" });
            mockFeedData({ tasks: [{ ...avoid, frequency: "Siempre" }], summary: { completed: 0, total: 1 } });
            render(<TodayPage />);
            const section = screen.getByRole("region", { name: "Tenlo en cuenta" });
            expect(within(section).getByText("Indicaciones continuas de tu equipo de atención. No hay nada que marcar.")).toBeInTheDocument();
        });
    });

    describe("ADR follow-up entry row", () => {
        it("is absent when no request is pending or the count has not loaded", () => {
            mockFeedData();
            const { rerender } = render(<TodayPage />);
            expect(screen.queryByRole("link", { name: /Questions from your care team/ })).not.toBeInTheDocument();
            pending.count = 2;
            pending.loaded = false;
            rerender(<TodayPage />);
            expect(screen.queryByRole("link", { name: /Questions from your care team/ })).not.toBeInTheDocument();
        });
        it.each([[1, "1 request is waiting for your answers"], [2, "2 requests are waiting for your answers"]])(
            "links to the follow-up view while %i request(s) are pending, above the symptom link", (count, text) => {
                pending.count = count;
                mockFeedData();
                render(<TodayPage />);
                const row = screen.getByRole("link", { name: /Questions from your care team/ });
                expect(row).toHaveAttribute("href", "/chat?view=follow-up");
                expect(row).toHaveTextContent(text);
                const symptom = screen.getByRole("link", { name: /Report a symptom/ });
                expect(symptom).toHaveAttribute("href", "/chat");
                expect(row.compareDocumentPosition(symptom) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
            });
        it.each([[1, "1 solicitud espera tus respuestas"], [2, "2 solicitudes esperan tus respuestas"]])(
            "localizes the row in es-MX with %i pending", (count, text) => {
                pending.count = count;
                usePatientProfile.mockReturnValue({ preferredLanguage: "es-MX", timezone: "America/Los_Angeles" });
                mockFeedData();
                render(<TodayPage />);
                const row = screen.getByRole("link", { name: /Preguntas de tu equipo de atención/ });
                expect(row).toHaveAttribute("href", "/chat?view=follow-up");
                expect(row).toHaveTextContent(text);
                expect(screen.getByRole("link", { name: /Reportar un síntoma/ })).toHaveAttribute("href", "/chat");
            });
    });
});
