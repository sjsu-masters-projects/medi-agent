import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import VisitsPage from "@/app/(app)/visits/page";
import { AppointmentStatus, type Appointment } from "@/types";

const respond = vi.fn();
const push = vi.fn();
const retrySettings = vi.fn();
const destination = vi.hoisted(() => ({ params: new URLSearchParams() }));
let settings: {
  profile: { preferredLanguage: "en-US" | "es-MX"; timezone: string } | null;
  loading: boolean;
  error: boolean;
  timezoneMissing: boolean;
  refresh: typeof retrySettings;
};
vi.mock("@/hooks/use-patient-profile", () => ({
  usePatientProfileState: () => settings,
}));

interface VisitsHookState {
  accessToken?: string;
  visits: Appointment[];
  loading: boolean;
  error: string | null;
  actionError: string | null;
  respond: typeof respond;
  respondingId: string | null;
  refresh: () => void;
}

let hookState: VisitsHookState;

vi.mock("next/navigation", () => ({
  useRouter: () => ({ back: vi.fn(), push }),
  useSearchParams: () => destination.params,
}));

vi.mock("@/hooks/use-visits-data", () => ({
  useVisitsData: () => hookState,
}));

function makeVisit(overrides: Partial<Appointment> = {}): Appointment {
  return {
    id: "appt-1",
    patientId: "pt-1",
    careTeamId: "ct-1",
    clinicianName: "Elena Park",
    scheduledAt: "2026-05-08T17:00:00Z",
    durationMinutes: 30,
    appointmentType: "follow_up",
    status: AppointmentStatus.PROPOSED,
    createdAt: "2026-05-07T10:00:00Z",
    reason: "Blood pressure check",
    ...overrides,
  };
}

beforeEach(() => {
  destination.params = new URLSearchParams();
  vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-05-07T00:30:00Z"));
  respond.mockReset();
  push.mockReset();
  retrySettings.mockReset();
  settings = {
    profile: { preferredLanguage: "en-US", timezone: "America/Los_Angeles" },
    loading: false,
    error: false,
    timezoneMissing: false,
    refresh: retrySettings,
  };
  hookState = {
    visits: [],
    loading: false,
    error: null,
    actionError: null,
    respond,
    respondingId: null,
    refresh: vi.fn(),
  };
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("VisitsPage cancelled by the care team", () => {
  const cancelled = (overrides: Partial<Appointment> = {}) =>
    makeVisit({
      status: AppointmentStatus.CANCELLED,
      cancelledBy: "clinician",
      cancelReasonCode: "clinic_closed",
      ...overrides,
    });
  it("shows the status and the reason in English", () => {
    hookState.visits = [cancelled({ cancelReasonCode: "other", cancelReason: "Water leak" })];
    render(<VisitsPage />);
    expect(screen.getByText("Cancelled")).toBeInTheDocument();
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent("Your care team cancelled this visit.");
    expect(note).toHaveTextContent("Reason: Other reason — Water leak");
  });
  it("shows the status and the reason in Spanish (draft wording)", () => {
    settings.profile = { preferredLanguage: "es-MX", timezone: "America/Los_Angeles" };
    hookState.visits = [cancelled()];
    render(<VisitsPage />);
    expect(screen.getByText("Cancelada")).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("Tu equipo de atención canceló esta cita.");
    expect(screen.getByRole("note")).toHaveTextContent("Motivo: La clínica está cerrada");
  });
  it("offers no actions on a cancelled visit and shows no care-team note for a patient's own cancel", () => {
    hookState.visits = [cancelled({ cancelledBy: undefined, cancelReasonCode: undefined })];
    render(<VisitsPage />);
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Accept|Cancel visit|Request a different time/ })).not.toBeInTheDocument();
  });
});

describe("VisitsPage", () => {
  it("focuses the exact visit without accepting or changing it", () => {
    destination.params = new URLSearchParams("appointmentId=exact-visit");
    hookState.visits = [makeVisit(), makeVisit({ id: "exact-visit" })];
    render(<VisitsPage />);
    expect(document.getElementById("visit-exact-visit")).toHaveFocus();
    expect(respond).not.toHaveBeenCalled();
  });
  it("shows an unavailable exact-visit destination", () => {
    destination.params = new URLSearchParams("appointmentId=revoked-visit");
    hookState.visits = [makeVisit()];
    render(<VisitsPage />);
    expect(screen.getByText("This visit is unavailable. Refresh your visits.")).toBeInTheDocument();
    expect(respond).not.toHaveBeenCalled();
  });
  it.each([
    ["en-US", "Open chat", false],
    ["en-US", "Open chat", true],
    ["es-MX", "Abrir chat", false],
    ["es-MX", "Abrir chat", true],
  ] as const)(
    "opens %s chat using %s with visits present: %s",
    (locale, label, hasVisits) => {
      settings.profile!.preferredLanguage = locale;
      hookState.visits = hasVisits ? [makeVisit()] : [];
      render(<VisitsPage />);
      fireEvent.click(screen.getByRole("button", { name: label }));
      expect(push).toHaveBeenCalledWith("/chat");
    },
  );

  it("prevents chat navigation while saving a visit response", () => {
    hookState.visits = [makeVisit()];
    hookState.respondingId = "appt-1";
    render(<VisitsPage />);
    expect(screen.getByRole("button", { name: "Open chat" })).toBeDisabled();
  });
  it.each(["en-US", "es-MX"] as const)(
    "offers calendar export only for booked visits in %s",
    (locale) => {
      settings.profile!.preferredLanguage = locale;
      hookState.accessToken = "synthetic-session";
      hookState.visits = Object.values(AppointmentStatus).map((status, index) =>
        makeVisit({ id: `visit-${index}`, status }),
      );
      render(<VisitsPage />);
      expect(
        screen.getAllByRole("button", {
          name:
            locale === "es-MX" ? "Agregar al calendario" : "Add to calendar",
        }),
      ).toHaveLength(2);
    },
  );
  it.each([
    [
      "en-US",
      "APPOINTMENT_CONFLICT",
      "This time overlaps another booked visit",
    ],
    [
      "es-MX",
      "APPOINTMENT_CONFLICT",
      "Este horario se empalma con otra cita programada",
    ],
    ["en-US", "APPOINTMENT_EXPIRED", "This offer has expired"],
    ["es-MX", "APPOINTMENT_EXPIRED", "Esta propuesta venció"],
    [
      "en-US",
      "APPOINTMENT_UNAVAILABLE",
      "This appointment is no longer available",
    ],
    ["es-MX", "APPOINTMENT_UNAVAILABLE", "Esta cita ya no está disponible"],
    ["en-US", "APPOINTMENT_PAST", "This appointment time has passed"],
    ["es-MX", "APPOINTMENT_PAST", "El horario de esta cita ya pasó"],
  ] as const)(
    "shows localized %s %s errors and keeps visits visible",
    (locale, code, message) => {
      settings.profile!.preferredLanguage = locale;
      hookState.visits = [makeVisit()];
      hookState.actionError = code;
      render(<VisitsPage />);
      expect(screen.getByRole("alert")).toHaveTextContent(message);
      expect(screen.getByText("Blood pressure check")).toBeInTheDocument();
      expect(
        screen.getByRole("button", {
          name: locale === "en-US" ? "Refresh visits" : "Actualizar citas",
        }),
      ).toBeInTheDocument();
    },
  );

  it.each([
    ["en-US", "Expired"],
    ["es-MX", "Vencida"],
  ] as const)(
    "shows %s expired history without response controls",
    (locale, label) => {
      settings.profile!.preferredLanguage = locale;
      hookState.visits = [
        makeVisit({
          status: AppointmentStatus.EXPIRED,
          patientNote: "As written",
        }),
      ];
      render(<VisitsPage />);
      expect(screen.getByText(label)).toBeInTheDocument();
      expect(screen.getByText(/As written/)).toBeInTheDocument();
      expect(screen.getAllByRole("button")).toHaveLength(2);
      expect(screen.getByRole("button", { name: locale === "en-US" ? "Refresh visits" : "Actualizar citas" })).toBeInTheDocument();
      expect(
        screen.getByRole("button", {
          name: locale === "en-US" ? "Open chat" : "Abrir chat",
        }),
      ).toBeInTheDocument();
    },
  );

  it("shows response deadlines in the saved Spanish timezone", () => {
    settings.profile!.preferredLanguage = "es-MX";
    hookState.visits = [
      makeVisit({
        proposalGroupId: "offer",
        proposalExpiresAt: "2026-05-08T16:00:00Z",
      }),
    ];
    render(<VisitsPage />);
    expect(
      screen.getByText(/Disponible hasta.*8 de mayo de 2026.*9:00/),
    ).toBeInTheDocument();
    expect(screen.getByText("America/Los_Angeles")).toBeInTheDocument();
  });

  it("shows an empty state when there are no visits", () => {
    render(<VisitsPage />);
    expect(screen.getByText(/No visits yet/i)).toBeInTheDocument();
  });

  it("shows a proposed visit and responds on accept/decline", () => {
    hookState.visits = [makeVisit()];
    render(<VisitsPage />);

    expect(screen.getByText(/Awaiting your response/i)).toBeInTheDocument();
    expect(screen.getByText(/Blood pressure check/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Accept/i }));
    expect(respond).toHaveBeenCalledWith("appt-1", "accept", undefined);

    fireEvent.click(screen.getByRole("button", { name: /Decline/i }));
    expect(respond).toHaveBeenCalledWith("appt-1", "decline", undefined);
  });

  it("lets the patient request a different time with a note", () => {
    hookState.visits = [makeVisit()];
    render(<VisitsPage />);

    fireEvent.click(
      screen.getByRole("button", { name: /Request a different time/i }),
    );
    fireEvent.change(screen.getByPlaceholderText(/mornings/i), {
      target: { value: "Afternoons please" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Send request/i }));

    expect(respond).toHaveBeenCalledWith(
      "appt-1",
      "request_alternative",
      "Afternoons please",
    );
  });

  it("lets the patient cancel a confirmed visit", () => {
    hookState.visits = [
      makeVisit({ id: "appt-2", status: AppointmentStatus.CONFIRMED }),
    ];
    render(<VisitsPage />);

    expect(screen.getByText("Confirmed")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Accept/i }),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Cancel visit/i }));
    fireEvent.click(
      screen.getByRole("button", { name: /Confirm cancellation/i }),
    );

    expect(respond).toHaveBeenCalledWith("appt-2", "cancel", "");
  });

  it("groups an alternative-requested visit under waiting, with no actions", () => {
    hookState.visits = [
      makeVisit({
        id: "appt-3",
        status: AppointmentStatus.ALTERNATIVE_REQUESTED,
        patientNote: "Mornings work better",
      }),
    ];
    render(<VisitsPage />);

    expect(screen.getByText(/Waiting on your care team/i)).toBeInTheDocument();
    expect(screen.getByText(/Mornings work better/i)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Cancel/i }),
    ).not.toBeInTheDocument();
  });

  it("shows an error state with the failure message", () => {
    hookState.error = "The network is unavailable.";
    render(<VisitsPage />);
    expect(
      screen.getByText(/Please try loading your visits again/i),
    ).toBeInTheDocument();
  });

  it("shows an action error inline without hiding the visits", () => {
    hookState.visits = [
      makeVisit({ id: "appt-4", status: AppointmentStatus.CONFIRMED }),
    ];
    hookState.actionError = "This appointment cannot be changed right now";
    render(<VisitsPage />);

    // The failed-action message shows...
    expect(
      screen.getByText(/Could not update this visit/i),
    ).toBeInTheDocument();
    // ...and the visit list is still rendered (not replaced by a load error).
    expect(screen.getByText("Confirmed")).toBeInTheDocument();
  });
});

describe("Visits settings and translation", () => {
  it("waits for settings before displaying appointment times", () => {
    settings.loading = true;
    settings.profile = null;
    hookState.visits = [makeVisit()];
    render(<VisitsPage />);
    expect(screen.getByText(/Loading your visit settings/)).toBeInTheDocument();
    expect(screen.queryByText("Blood pressure check")).not.toBeInTheDocument();
  });

  it.each([undefined, "", "not/a-timezone"])(
    "uses labelled UTC for an unavailable zone (%s)",
    (timezone) => {
      settings.profile = {
        preferredLanguage: "es-MX",
        timezone: timezone ?? "UTC",
      };
      settings.timezoneMissing = timezone === undefined || timezone === "";
      hookState.visits = [makeVisit()];
      render(<VisitsPage />);
      expect(
        screen.getByText(/Los horarios se muestran en UTC/),
      ).toBeInTheDocument();
      expect(screen.getByText("UTC")).toBeInTheDocument();
      fireEvent.click(
        screen.getByRole("button", { name: "Intentar de nuevo" }),
      );
      expect(retrySettings).toHaveBeenCalledOnce();
    },
  );

  it("keeps visits usable in English and UTC after profile failure", () => {
    settings.profile = null;
    settings.error = true;
    settings.timezoneMissing = true;
    hookState.visits = [makeVisit()];
    render(<VisitsPage />);
    expect(screen.getByText(/Times are shown in UTC/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    expect(respond).toHaveBeenCalledWith("appt-1", "accept", undefined);
  });

  it("translates dates, controls and prompts while preserving user text", () => {
    settings.profile!.preferredLanguage = "es-MX";
    hookState.visits = [makeVisit({ patientNote: "Keep my original note" })];
    render(<VisitsPage />);
    expect(
      screen.getByRole("heading", { name: "Citas", level: 1 }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/viernes, 8 de mayo de 2026, 10:00/),
    ).toBeInTheDocument();
    expect(screen.getByText("America/Los_Angeles")).toBeInTheDocument();
    expect(screen.getByText("Propuesta")).toBeInTheDocument();
    expect(screen.getByText("Blood pressure check")).toBeInTheDocument();
    expect(screen.getByText(/Keep my original note/)).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Solicitar otro horario" }),
    );
    fireEvent.change(
      screen.getByLabelText("¿Qué horarios te convienen más? (opcional)"),
      { target: { value: "Por la tarde" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Enviar solicitud" }));
    expect(respond).toHaveBeenCalledWith(
      "appt-1",
      "request_alternative",
      "Por la tarde",
    );
  });

  it("localizes errors and retry without exposing server text", () => {
    settings.profile!.preferredLanguage = "es-MX";
    hookState.error = "Private raw backend failure";
    const view = render(<VisitsPage />);
    expect(screen.queryByText(hookState.error)).not.toBeInTheDocument();
    expect(
      screen.getByText("No se pudieron cargar tus citas"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Intentar de nuevo" }));
    expect(hookState.refresh).toHaveBeenCalledOnce();
    hookState.error = null;
    hookState.actionError = "Raw English action error";
    hookState.visits = [makeVisit({ status: AppointmentStatus.CONFIRMED })];
    view.rerender(<VisitsPage />);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "No se pudo actualizar esta cita",
    );
    expect(screen.queryByText(hookState.actionError)).not.toBeInTheDocument();
    expect(screen.getByText("Confirmada")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancelar cita" }));
    expect(
      screen.getByLabelText("Motivo de la cancelación (opcional)"),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Confirmar cancelación" }),
    );
    expect(respond).toHaveBeenCalledWith("appt-1", "cancel", "");
  });
});

describe("Spanish Visits states", () => {
  it("translates the empty state", () => {
    settings.profile!.preferredLanguage = "es-MX";
    render(<VisitsPage />);
    expect(screen.getByText("Aún no tienes citas")).toBeInTheDocument();
  });
  it.each([
    [AppointmentStatus.SCHEDULED, "Programada", "Próximas citas"],
    [AppointmentStatus.DECLINED, "Rechazada", "Citas pasadas y otras"],
    [
      AppointmentStatus.ALTERNATIVE_REQUESTED,
      "Cambio solicitado",
      "Esperando a tu equipo de atención",
    ],
    [AppointmentStatus.CANCELLED, "Cancelada", "Citas pasadas y otras"],
    [AppointmentStatus.COMPLETED, "Completada", "Citas pasadas y otras"],
    [AppointmentStatus.NO_SHOW, "No asististe", "Citas pasadas y otras"],
  ])("translates status %s and its group", (status, label, group) => {
    settings.profile!.preferredLanguage = "es-MX";
    hookState.visits = [makeVisit({ status })];
    render(<VisitsPage />);
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: `${group} (1)` }),
    ).toBeInTheDocument();
  });
});

describe("Visit details and chronological groups", () => {
  it("moves an elapsed booking into history while Visits remains open", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-05-07T00:30:00Z"));
    hookState.visits = [
      makeVisit({
        status: "confirmed",
        scheduledAt: "2026-05-07T00:31:00Z",
        notes: "Synthetic preparation",
      }),
    ];
    render(<VisitsPage />);
    expect(
      screen.getByRole("heading", { name: "Upcoming (1)" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Synthetic preparation")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(120000);
    });
    expect(
      screen.queryByRole("heading", { name: "Upcoming (1)" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Past & other (1)" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Synthetic preparation")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Cancel visit" }),
    ).not.toBeInTheDocument();
  });
  it.each([
    ["en-US", "follow_up", "Follow-up"],
    ["en-US", "initial", "First visit"],
    ["en-US", "routine", "Routine check"],
    ["en-US", "urgent", "Urgent"],
    ["en-US", "pre_op", "Pre-operative"],
    ["es-MX", "follow_up", "Seguimiento"],
    ["es-MX", "initial", "Primera consulta"],
    ["es-MX", "routine", "Revisión de rutina"],
    ["es-MX", "urgent", "Urgente"],
    ["es-MX", "pre_op", "Preoperatoria"],
  ] as const)(
    "shows %s %s type and duration",
    (locale, appointmentType, label) => {
      settings.profile!.preferredLanguage = locale;
      hookState.visits = [makeVisit({ appointmentType, durationMinutes: 45 })];
      render(<VisitsPage />);
      expect(screen.getByText(`${label} · 45 min`)).toBeInTheDocument();
    },
  );

  it.each(["en-US", "es-MX"] as const)(
    "shows authored preparation notes on future bookings and offers in %s",
    (locale) => {
      settings.profile!.preferredLanguage = locale;
      hookState.visits = [
        makeVisit({
          status: "confirmed",
          notes: "Bring the synthetic inhaler",
        }),
        makeVisit({
          id: "offer",
          proposalGroupId: "group",
          notes: "Bring synthetic records",
          durationMinutes: 60,
        }),
        makeVisit({
          id: "past",
          status: "confirmed",
          scheduledAt: "2026-05-06T00:00:00Z",
          notes: "Past preparation",
        }),
        makeVisit({ id: "no-notes", status: "scheduled", notes: undefined }),
      ];
      render(<VisitsPage />);
      const label =
        locale === "es-MX" ? "Notas de preparación" : "Preparation notes";
      expect(screen.getAllByText(label)).toHaveLength(2);
      expect(
        screen.getByText("Bring the synthetic inhaler"),
      ).toBeInTheDocument();
      expect(screen.getByText("Bring synthetic records")).toBeInTheDocument();
      expect(screen.queryByText("Past preparation")).not.toBeInTheDocument();
      expect(
        screen.getByText(
          `${locale === "es-MX" ? "Seguimiento" : "Follow-up"} · 60 min`,
        ),
      ).toBeInTheDocument();
    },
  );

  it("orders future bookings earliest first and history newest first by exact instant", () => {
    hookState.visits = [
      makeVisit({
        id: "later",
        status: "scheduled",
        scheduledAt: "2026-05-08T17:00:00Z",
        reason: "Later booking",
      }),
      makeVisit({
        id: "old",
        status: "confirmed",
        scheduledAt: "2026-05-05T17:00:00Z",
        reason: "Old booking",
      }),
      makeVisit({
        id: "next",
        status: "confirmed",
        scheduledAt: "2026-05-07T01:00:00Z",
        reason: "Next booking",
      }),
      makeVisit({
        id: "recent",
        status: "scheduled",
        scheduledAt: "2026-05-07T00:00:00Z",
        reason: "Recent booking",
      }),
      makeVisit({
        id: "cancelled",
        status: "cancelled",
        scheduledAt: "2026-05-09T17:00:00Z",
        reason: "Cancelled future booking",
      }),
      makeVisit({
        id: "invalid",
        status: "confirmed",
        scheduledAt: "invalid",
        reason: "Invalid timestamp",
      }),
    ];
    render(<VisitsPage />);
    expect(screen.getByText("2 upcoming visits.")).toBeInTheDocument();
    const upcoming = within(
      screen.getByRole("heading", { name: "Upcoming (2)" }).closest("section")!,
    );
    const history = within(
      screen
        .getByRole("heading", { name: "Past & other (4)" })
        .closest("section")!,
    );
    expect(
      upcoming
        .getAllByText(/^(Next|Later) booking$/)
        .map((node) => node.textContent),
    ).toEqual(["Next booking", "Later booking"]);
    expect(
      history
        .getAllByText(
          /^(Cancelled future booking|Recent booking|Old booking|Invalid timestamp)$/,
        )
        .map((node) => node.textContent),
    ).toEqual([
      "Cancelled future booking",
      "Recent booking",
      "Old booking",
      "Invalid timestamp",
    ]);
    expect(
      upcoming.getByText(/Wednesday, May 6, 2026 at 6:00 PM/),
    ).toBeInTheDocument();
    expect(
      history.queryByRole("button", { name: "Cancel visit" }),
    ).not.toBeInTheDocument();
  });

  it.each([
    ["en-US", 1, "1 upcoming visit."],
    ["en-US", 2, "2 upcoming visits."],
    ["es-MX", 1, "1 próxima cita."],
    ["es-MX", 2, "2 próximas citas."],
  ] as const)(
    "counts %s future bookings with singular/plural copy",
    (locale, count, summary) => {
      settings.profile!.preferredLanguage = locale;
      hookState.visits = [
        ...Array.from({ length: count }, (_, index) =>
          makeVisit({
            id: `booked-${index}`,
            status: index ? "confirmed" : "scheduled",
          }),
        ),
        makeVisit({ id: "offer-a", proposalGroupId: "offer" }),
        makeVisit({ id: "offer-b", proposalGroupId: "offer" }),
        makeVisit({ id: "cancelled", status: "cancelled" }),
        makeVisit({
          id: "past",
          status: "confirmed",
          scheduledAt: "2026-05-06T00:00:00Z",
        }),
      ];
      render(<VisitsPage />);
      expect(screen.getByText(summary)).toBeInTheDocument();
      expect(
        screen.getByRole("heading", {
          name: `${locale === "es-MX" ? "Esperando tu respuesta" : "Awaiting your response"} (1)`,
        }),
      ).toBeInTheDocument();
    },
  );
});

describe("Grouped appointment offers", () => {
  function offerSlots() {
    return [
      makeVisit({
        id: "slot-late",
        proposalGroupId: "offer-1",
        scheduledAt: "2026-10-02T17:00:00Z",
      }),
      makeVisit({
        id: "slot-early",
        proposalGroupId: "offer-1",
        scheduledAt: "2026-10-01T17:00:00Z",
      }),
    ];
  }
  it("shows one offer with sorted choices and sends the chosen slot", () => {
    hookState.visits = offerSlots();
    render(<VisitsPage />);
    expect(
      screen.getAllByText("Your clinician offered these times"),
    ).toHaveLength(1);
    const choices = screen.getAllByRole("button", {
      name: /^Choose this time:/,
    });
    expect(choices).toHaveLength(2);
    expect(choices[0]).toHaveAccessibleName(/October 1.*America\/Los_Angeles/);
    fireEvent.click(choices[0]);
    expect(respond).toHaveBeenCalledWith("slot-early", "accept");
    expect(
      screen.queryByRole("button", { name: "Cancel" }),
    ).not.toBeInTheDocument();
  });
  it("declines the whole offer with an optional note", () => {
    hookState.visits = offerSlots();
    render(<VisitsPage />);
    fireEvent.click(
      screen.getByRole("button", { name: "Decline these times" }),
    );
    fireEvent.change(screen.getByLabelText("Reason for declining (optional)"), {
      target: { value: "Out of town" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Decline offer" }));
    expect(respond).toHaveBeenCalledWith(
      "slot-early",
      "decline",
      "Out of town",
    );
  });
  it("requests new times in Spanish and disables every choice while responding", () => {
    settings.profile!.preferredLanguage = "es-MX";
    hookState.visits = offerSlots();
    const view = render(<VisitsPage />);
    fireEvent.click(
      screen.getByRole("button", { name: "Solicitar otros horarios" }),
    );
    fireEvent.change(
      screen.getByLabelText("¿Qué horarios te convienen más? (opcional)"),
      { target: { value: "Por la tarde" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Enviar solicitud" }));
    expect(respond).toHaveBeenCalledWith(
      "slot-early",
      "request_alternative",
      "Por la tarde",
    );
    hookState.respondingId = "slot-early";
    view.rerender(<VisitsPage />);
    for (const button of screen.getAllByRole("button"))
      expect(button).toBeDisabled();
  });
  it("keeps unrelated offers and legacy proposals separate", () => {
    hookState.visits = [
      ...offerSlots(),
      makeVisit({ id: "other", proposalGroupId: "offer-2" }),
      makeVisit({ id: "legacy" }),
    ];
    render(<VisitsPage />);
    expect(
      screen.getAllByText("Your clinician offered these times"),
    ).toHaveLength(2);
    expect(
      screen.getAllByRole("button", { name: /^Choose this time:/ }),
    ).toHaveLength(3);
    expect(screen.getByRole("button", { name: "Accept" })).toBeInTheDocument();
  });
});

describe("Unchosen offer times", () => {
  const group = { proposalGroupId: "offer-1" };
  function chosenWithSiblings(chosenStatus: Appointment["status"] = AppointmentStatus.CONFIRMED) {
    return [
      makeVisit({ id: "chosen", ...group, status: chosenStatus, scheduledAt: "2026-05-11T17:00:00Z" }),
      makeVisit({ id: "sib-1", ...group, status: "withdrawn", scheduledAt: "2026-05-12T17:00:00Z" }),
      makeVisit({ id: "sib-2", ...group, status: "withdrawn", scheduledAt: "2026-05-13T17:00:00Z" }),
    ];
  }
  it("shows the chosen time as upcoming and hides the unchosen times", () => {
    hookState.visits = chosenWithSiblings();
    render(<VisitsPage />);
    expect(screen.getByRole("heading", { name: "Upcoming (1)" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Past & other/ })).not.toBeInTheDocument();
    expect(screen.queryByText("Withdrawn")).not.toBeInTheDocument();
  });
  it("counts only real past visits in the history header", () => {
    hookState.visits = [
      ...chosenWithSiblings(),
      makeVisit({ id: "clinic-cancelled", status: "cancelled", scheduledAt: "2026-05-09T17:00:00Z" }),
    ];
    render(<VisitsPage />);
    expect(screen.getByRole("heading", { name: "Past & other (1)" })).toBeInTheDocument();
    expect(screen.getByText("Cancelled")).toBeInTheDocument();
  });
  it("keeps a withdrawn time that no other time of its offer was chosen for", () => {
    hookState.visits = [
      makeVisit({ id: "w", ...group, status: "withdrawn" }),
      makeVisit({ id: "d", ...group, status: "declined" }),
    ];
    render(<VisitsPage />);
    expect(screen.getByRole("heading", { name: "Past & other (2)" })).toBeInTheDocument();
  });
  it("still hides unchosen times after the chosen visit is cancelled, and shows the cancellation", () => {
    hookState.visits = chosenWithSiblings("cancelled");
    render(<VisitsPage />);
    expect(screen.getByRole("heading", { name: "Past & other (1)" })).toBeInTheDocument();
  });
});

describe("Clinic on visits", () => {
  it.each([
    ["en-US", "at Harbor Clinic"],
    ["es-MX", "en Harbor Clinic"],
  ] as const)("shows the clinic under a visit card in %s", (locale, text) => {
    settings.profile!.preferredLanguage = locale;
    hookState.visits = [makeVisit({ clinicId: "c1", clinicName: "Harbor Clinic" })];
    render(<VisitsPage />);
    const line = screen.getByText(text);
    expect(line.className).toContain("text-muted");
    expect(line.className).toContain("break-words");
  });
  it.each([
    ["en-US", "at Harbor Clinic"],
    ["es-MX", "en Harbor Clinic"],
  ] as const)("shows the clinic on an offer card in %s", (locale, text) => {
    settings.profile!.preferredLanguage = locale;
    hookState.visits = [
      makeVisit({ id: "o1", proposalGroupId: "g", clinicName: "Harbor Clinic" }),
      makeVisit({ id: "o2", proposalGroupId: "g", clinicName: "Harbor Clinic" }),
    ];
    render(<VisitsPage />);
    expect(screen.getAllByText(text)).toHaveLength(1);
  });
  it("hides the clinic line when no clinic is known", () => {
    hookState.visits = [
      makeVisit(),
      makeVisit({ id: "o1", proposalGroupId: "g" }),
    ];
    render(<VisitsPage />);
    expect(screen.queryByText(/^at /)).not.toBeInTheDocument();
  });
  it("shows each card with its own clinic for a multi-clinic patient", () => {
    hookState.visits = [
      makeVisit({ id: "a", status: AppointmentStatus.CONFIRMED, clinicName: "North Clinic" }),
      makeVisit({ id: "b", status: AppointmentStatus.CONFIRMED, clinicName: "South Clinic" }),
    ];
    render(<VisitsPage />);
    const north = screen.getByText("at North Clinic").closest("article")!;
    const south = screen.getByText("at South Clinic").closest("article")!;
    expect(north).not.toBe(south);
    expect(within(north).queryByText("at South Clinic")).not.toBeInTheDocument();
  });
});

describe("the clinician's offer note in the patient's language", () => {
  const note = "Follow-up for muscle aches after the atorvastatin increase: repeat CK.";
  const spanishNote = "Seguimiento por dolores musculares tras subir la atorvastatina: repetir CK.";
  function spanishPatient() {
    settings.profile = { preferredLanguage: "es-MX", timezone: "America/Los_Angeles" };
  }
  it("shows the reviewed translation labelled, with the original one tap away", () => {
    spanishPatient();
    hookState.visits = [makeVisit({ reason: note, reasonTranslation: spanishNote, reasonTranslationLocale: "es-MX", reasonTranslationModelId: "m", reasonLocale: "en-US" })];
    render(<VisitsPage />);
    expect(screen.getByText(spanishNote)).toBeInTheDocument();
    expect(screen.queryByText(note)).not.toBeInTheDocument();
    expect(screen.getByText(/Traducido del inglés/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ver original" }));
    expect(screen.getByText(note)).toBeInTheDocument();
    expect(screen.queryByText(spanishNote)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ver traducción" }));
    expect(screen.getByText(spanishNote)).toBeInTheDocument();
  });
  it("labels an older English note that has no translation", () => {
    spanishPatient();
    hookState.visits = [makeVisit({ reason: note, reasonLocale: "en-US" })];
    render(<VisitsPage />);
    expect(screen.getByText(note)).toBeInTheDocument();
    expect(screen.getByText("Escrito en inglés por tu equipo de atención")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ver original" })).not.toBeInTheDocument();
  });
  it("leaves an English patient's note exactly as written", () => {
    hookState.visits = [makeVisit({ reason: note, reasonLocale: "en-US" })];
    render(<VisitsPage />);
    expect(screen.getByText(note)).toBeInTheDocument();
    expect(screen.queryByText(/Written in|Translated from|Traducido/)).not.toBeInTheDocument();
  });
  it("never uses a translation that is not in the patient's own language", () => {
    hookState.visits = [makeVisit({ reason: note, reasonTranslation: spanishNote, reasonTranslationLocale: "es-MX", reasonLocale: "en-US" })];
    render(<VisitsPage />);
    expect(screen.getByText(note)).toBeInTheDocument();
    expect(screen.queryByText(spanishNote)).not.toBeInTheDocument();
  });
});
