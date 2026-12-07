import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CareConversations } from "@/components/features/care-conversations";
import { careConversations } from "@/services/care-conversations";
import { api } from "@/services/api";
import type { CareConversation, CareConversationMessage } from "@/types/care-conversations";

const auth = vi.hoisted(() => ({ accessToken: "synthetic-token", user: { id: "patient" } }));
vi.mock("@/services/api", () => ({ api: { get: vi.fn() } }));
vi.mock("react-redux", () => ({ useSelector: (select: (state: unknown) => unknown) => select({ auth }) }));
vi.mock("@/services/care-conversations", () => ({
  careConversations: { recipients: vi.fn(), list: vi.fn(), open: vi.fn(), messages: vi.fn(), send: vi.fn(), read: vi.fn(), translate: vi.fn() },
}));
const thread: CareConversation = {
  id: "thread-one", patient_id: "patient", clinician_id: "clinician-one",
  patient_name: "Synthetic Patient", clinician_name: "Dr. One", clinic_name: "Clinic One",
  last_message_at: null, last_message_preview: null, unread_count: 2, writable: true,
};
const message = (id: string, body = id, created_at = "2026-10-09T10:00:00Z"): CareConversationMessage => ({
  id, body, created_at, conversation_id: thread.id, sender_id: "clinician-one", sender_role: "clinician", sender_name: "Dr. One",
});
async function select() {
  fireEvent.click(await screen.findByRole("button", { name: /Dr. One · Clinic One/ }));
  await screen.findByText("Newest reply");
}
beforeEach(() => {
  vi.resetAllMocks();
  auth.accessToken = "synthetic-token"; auth.user = { id: "patient" };
  vi.mocked(careConversations.recipients).mockResolvedValue([
    { id: "clinician-one", name: "Dr. One", clinic_name: "Clinic One", role: "clinician" },
    { id: "clinician-two", name: "Dr. Two", clinic_name: "Clinic Two", role: "clinician" },
  ]);
  vi.mocked(careConversations.list).mockResolvedValue([thread]);
  vi.mocked(careConversations.open).mockResolvedValue(thread);
  vi.mocked(careConversations.messages).mockResolvedValue({ items: [message("newest", "Newest reply")], next_cursor: null });
  vi.mocked(careConversations.read).mockResolvedValue({ read_at: "2026-10-09T10:00:00Z" });
  vi.mocked(careConversations.send).mockResolvedValue(message("sent", "My question", "2026-10-09T11:00:00Z"));
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

it("preserves the explicitly attached activity and send key through an uncertain retry", async () => {
  vi.mocked(api.get).mockResolvedValue({ items: [{ id: "approved-item", title: "Hydration", frequency: "daily", is_removed: false }] });
  vi.mocked(careConversations.send).mockRejectedValueOnce(new TypeError("network interrupted"));
  render(<CareConversations compact />);
  await select();
  fireEvent.click(screen.getByRole("button", { name: "Ask about a plan activity" }));
  await screen.findByRole("option", { name: "Hydration" });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "approved-item" } });
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "How often?" } });
  fireEvent.click(screen.getByRole("button", { name: "Send message" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled());
  const first = vi.mocked(careConversations.send).mock.calls[0];
  expect(first[4]).toBe("approved-item");
  expect(screen.getByRole("combobox")).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(careConversations.send).toHaveBeenCalledTimes(2));
  expect(vi.mocked(careConversations.send).mock.calls[1]).toEqual(first);
  await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue(""));
});

describe("non-blocking message translation", () => {
  const pendingMessage = (id: string, body = "Take 5 mg daily") => ({ ...message(id, body), sender_role: "clinician", translation_pending: true });
  const result = (id: string, overrides = {}) => ({
    message_id: id, translation: "Toma 5 mg al dia", translation_locale: "es-MX", translation_guard_passed: true, translation_pending: false, ...overrides,
  });
  async function open() {
    render(<CareConversations compact locale="es-MX" />);
    fireEvent.click(await screen.findByRole("button", { name: /Dr. One · Clinic One/ }));
  }
  it("shows the original with a subtle Translating note, then swaps in the translation", async () => {
    let finish!: (value: ReturnType<typeof result>) => void;
    vi.mocked(careConversations.messages).mockResolvedValue({ items: [pendingMessage("m1")], next_cursor: null });
    vi.mocked(careConversations.translate).mockReturnValue(new Promise((done) => { finish = done; }));
    await open();
    expect(await screen.findByText("Take 5 mg daily")).toBeInTheDocument();
    expect(screen.getByText("Traduciendo…")).toBeInTheDocument();
    expect(careConversations.translate).toHaveBeenCalledWith("synthetic-token", "thread-one", "m1");
    await act(async () => finish(result("m1")));
    await screen.findByText("Toma 5 mg al dia");
    expect(screen.queryByText("Traduciendo…")).not.toBeInTheDocument();
  });
  it("keeps the original when the safety check fails or the request errors", async () => {
    vi.mocked(careConversations.messages).mockResolvedValue({ items: [pendingMessage("m1"), pendingMessage("m2", "Take 5 mg daily two")], next_cursor: null });
    vi.mocked(careConversations.translate).mockImplementation(async (_t, _c, id) => {
      if (id === "m2") throw new Error("provider down");
      return result(id, { translation_guard_passed: false });
    });
    await open();
    await screen.findByText("Traducción automática no disponible para este mensaje");
    expect(screen.getByText("Take 5 mg daily")).toBeInTheDocument();
    expect(screen.queryByText("Toma 5 mg al dia")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("Traduciendo…")).not.toBeInTheDocument());
    expect(screen.getByText("Take 5 mg daily two")).toBeInTheDocument();
  });
  it("asks for at most three translations at a time and does not block the reader", async () => {
    const gates: Array<() => void> = [];
    vi.mocked(careConversations.messages).mockResolvedValue({
      items: ["m1", "m2", "m3", "m4", "m5"].map((id, index) => ({ ...pendingMessage(id, `Take 5 mg daily ${index}`), created_at: `2026-10-09T10:0${index}:00Z` })),
      next_cursor: null,
    });
    vi.mocked(careConversations.translate).mockImplementation((_t, _c, id) => new Promise((done) => { gates.push(() => done(result(id))); }));
    await open();
    await waitFor(() => expect(careConversations.translate).toHaveBeenCalledTimes(3));
    expect(screen.getByRole("textbox")).toBeEnabled();
    await act(async () => gates.shift()!());
    await waitFor(() => expect(careConversations.translate).toHaveBeenCalledTimes(4));
  });
  it("makes no translation request when nothing is pending (the English-language patient case)", async () => {
    vi.mocked(careConversations.messages).mockResolvedValue({ items: [message("m1", "Hello, how are you today?")], next_cursor: null });
    await open();
    await screen.findByText("Hello, how are you today?");
    expect(careConversations.translate).not.toHaveBeenCalled();
  });
});

describe("human conversations", () => {
  it("prepares a record request only after recipient choice and sends through the existing explicit message path", async () => {
    vi.mocked(api.get).mockResolvedValue({ id: "source-record", patient_id: "patient", file_name: "synthetic-source.pdf" });
    render(<CareConversations compact recordRequestId="source-record" recipientId="clinician-two" />);
    await screen.findByText(/Choose a care-team member to request a record correction/);
    expect(careConversations.open).not.toHaveBeenCalled();
    expect(careConversations.messages).not.toHaveBeenCalled();
    expect(careConversations.send).not.toHaveBeenCalled();
    await select();
    fireEvent.click(await screen.findByRole("button", { name: "Prepare request" }));
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toContain("Original file: synthetic-source.pdf");
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).not.toContain("source-record");
    expect(careConversations.send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(careConversations.send).toHaveBeenCalledWith("synthetic-token", "thread-one", expect.stringContaining("Original file: synthetic-source.pdf"), expect.any(String)));
  });

  it("requires choosing a recipient again for a new request and retains an unrelated draft", async () => {
    vi.mocked(api.get).mockResolvedValue({ id: "source-record", patient_id: "patient", file_name: "synthetic-source.pdf" });
    const { rerender } = render(<CareConversations compact />);
    await select();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "My unsent private question" } });
    rerender(<CareConversations compact recordRequestId="source-record" />);
    await screen.findByText(/Choose a care-team member to request a record correction/);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await select();
    expect(screen.getByRole("textbox")).toHaveValue("My unsent private question");
    expect(await screen.findByRole("button", { name: "Prepare request" })).toBeDisabled();
    expect(careConversations.send).not.toHaveBeenCalled();
  });
  it.each([
    ["en-US", "Automatic translation unavailable for this message"],
    ["es-MX", "Traducción automática no disponible para este mensaje"],
  ] as const)("shows the original, not a translation whose safety check failed (%s)", async (locale, note) => {
    vi.mocked(careConversations.messages).mockResolvedValue({
      items: [{ ...message("newest", "Take 5 mg daily"), translation: "Toma 50 mg al dia", translation_locale: "es-MX", translation_guard_passed: false }],
      next_cursor: null,
    });
    render(<CareConversations compact locale={locale} />);
    fireEvent.click(await screen.findByRole("button", { name: /Dr. One · Clinic One/ }));
    await screen.findByText("Take 5 mg daily");
    expect(screen.queryByText("Toma 50 mg al dia")).not.toBeInTheDocument();
    expect(screen.getByText(note)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Ver original|Show original/ })).not.toBeInTheDocument();
  });
  it("shows a translation whose safety check passed as the main text", async () => {
    vi.mocked(careConversations.messages).mockResolvedValue({
      items: [{ ...message("newest", "Take 5 mg daily"), translation: "Toma 5 mg al dia", translation_locale: "es-MX", translation_guard_passed: true }],
      next_cursor: null,
    });
    render(<CareConversations compact locale="es-MX" />);
    fireEvent.click(await screen.findByRole("button", { name: /Dr. One · Clinic One/ }));
    await screen.findByText("Toma 5 mg al dia");
  });
  it("never shows a translation into another language than the patient's own", async () => {
    vi.mocked(careConversations.messages).mockResolvedValue({
      items: [{ ...message("newest", "Take 5 mg daily"), translation: "Toma 5 mg al dia", translation_locale: "es-MX", translation_guard_passed: true }],
      next_cursor: null,
    });
    render(<CareConversations compact locale="en-US" />);
    fireEvent.click(await screen.findByRole("button", { name: /Dr. One · Clinic One/ }));
    await screen.findByText("Take 5 mg daily");
    expect(screen.queryByText("Toma 5 mg al dia")).not.toBeInTheDocument();
  });
  it("opens only the exact addressed conversation from a notification", async () => {
    vi.mocked(careConversations.list).mockResolvedValue([thread, { ...thread, id: "thread-two", clinician_id: "clinician-two", clinician_name: "Dr. Two" }]);
    render(<CareConversations compact conversationId="thread-two" />);
    await screen.findByRole("heading", { name: "Dr. Two" });
    // The heading renders before the thread's first page is requested.
    await waitFor(() => expect(careConversations.messages).toHaveBeenCalledWith("synthetic-token", "thread-two", undefined));
    expect(careConversations.open).not.toHaveBeenCalled();
  });
  it("shows unavailable rather than opening another thread for a missing exact conversation", async () => {
    render(<CareConversations compact conversationId="revoked-thread" />);
    await screen.findByText("This conversation is unavailable. Choose an authorized contact.");
    expect(careConversations.messages).not.toHaveBeenCalled();
    expect(careConversations.open).not.toHaveBeenCalled();
  });
  it("opens a new thread only for an authorized requested recipient", async () => {
    render(<CareConversations compact recipientId="clinician-two" />);
    await waitFor(() => expect(careConversations.open).toHaveBeenCalledWith("synthetic-token", "clinician-two"));
  });
  it("does not open a revoked requested recipient", async () => {
    render(<CareConversations compact recipientId="revoked-clinician" />);
    await screen.findByText("This conversation is unavailable. Choose an authorized contact.");
    expect(careConversations.open).not.toHaveBeenCalled();
  });
  it.each(["en-US", "es-MX"] as const)("keeps emergency wording after the contacts and labels the compact thread actions (%s)", async (locale) => {
    const spanish = locale === "es-MX";
    const view = render(<CareConversations compact locale={locale} />);
    const notice = screen.getByRole("note");
    expect(notice).toHaveTextContent(spanish ? "Estos mensajes no se supervisan continuamente. Para una emergencia, llama al 911." : "Messages are not continuously monitored. For an emergency, call 911.");
    expect(await screen.findByRole("heading", { name: spanish ? "Tu equipo clínico" : "Your care team" })).toBeInTheDocument();
    const contact = await screen.findByRole("button", { name: /Dr. One · Clinic One/ });
    expect(contact.compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(contact);
    await screen.findByText("Newest reply");
    const heading = screen.getByRole("heading", { name: "Dr. One" });
    const header = heading.closest("header")!;
    expect(header).toHaveTextContent("Clinic One · Synthetic Patient");
    expect(screen.getByRole("button", { name: spanish ? "Volver a conversaciones" : "Back to conversations" }).closest("header")).toBe(header);
    expect(screen.getByRole("button", { name: spanish ? "Actualizar" : "Refresh" }).closest("header")).toBe(header);
    expect(screen.getByRole("button", { name: spanish ? "Enviar mensaje" : "Send message" })).toBeDisabled();
    expect(notice).toBeVisible();
    view.unmount();
  });

  it("keeps the emergency notice visible when inbox loading fails", async () => {
    vi.mocked(careConversations.list).mockRejectedValueOnce(new TypeError());
    render(<CareConversations compact />);
    expect(screen.getByRole("note")).toHaveTextContent("For an emergency, call 911.");
    await screen.findByRole("alert");
    expect(screen.getByRole("note")).toBeVisible();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeEnabled();
  });

  it("opens a compact addressed thread, retains its uncertain retry through inbox return and restores contact focus", async () => {
    const presentation = vi.fn();
    vi.mocked(careConversations.send).mockRejectedValueOnce(new TypeError());
    render(<CareConversations compact onThreadPresentationChange={presentation} />);
    expect(await screen.findByText("2 unread")).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    await select();
    expect(presentation).toHaveBeenLastCalledWith(thread.id);
    expect(screen.queryByRole("button", { name: /Dr. One · Clinic One/ })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Preserved question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText(/Send could not be confirmed/);
    const first = vi.mocked(careConversations.send).mock.calls[0];
    fireEvent.click(screen.getByRole("button", { name: "Back to conversations" }));
    expect(presentation).toHaveBeenLastCalledWith(null);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    const contact = screen.getByRole("button", { name: /Dr. One · Clinic One/ });
    await waitFor(() => expect(contact).toHaveFocus());
    fireEvent.click(contact);
    await waitFor(() => expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled());
    expect(screen.getByRole("textbox")).toHaveValue("Preserved question");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(careConversations.send).toHaveBeenCalledTimes(2));
    expect(vi.mocked(careConversations.send).mock.calls[1]).toEqual(first);
  });

  it("puts the explicit recipient chooser in a dismissible sheet without selecting or opening a recipient", async () => {
    render(<CareConversations compact locale="es-MX" />);
    const trigger = await screen.findByRole("button", { name: "Nuevo mensaje" });
    trigger.focus();
    fireEvent.click(trigger);
    expect(screen.getByRole("dialog", { name: "Nuevo mensaje" })).toBeInTheDocument();
    expect(await screen.findByRole("combobox", { name: "Elegir destinatario" })).toHaveValue("");
    expect(screen.getByRole("button", { name: "Abrir conversación" })).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    expect(careConversations.open).not.toHaveBeenCalled();
    expect(careConversations.messages).not.toHaveBeenCalled();
  });

  it("preserves human text across interface locale changes without inventing a language or exposing IDs", async () => {
    const view = render(<CareConversations />);
    await select();
    expect(screen.getByText(/Your messages are sent as you write them/)).toBeInTheDocument();
    view.rerender(<CareConversations locale="es-MX" />);
    expect(screen.getByText("Newest reply")).toBeInTheDocument();
    expect(screen.getByText(/Tus mensajes se envían tal como los escribes/)).toBeInTheDocument();
    expect(screen.queryByText(/thread-one|clinician-one|newest/)).not.toBeInTheDocument();
    expect(screen.queryByText(/^Online$/)).not.toBeInTheDocument();
  });

  it("requires one explicit recipient and opens only that clinician's thread", async () => {
    render(<CareConversations />);
    await screen.findByRole("option", { name: /Dr. Two/ });
    expect(screen.getByRole("button", { name: "Open conversation" })).toBeDisabled();
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "clinician-two" } });
    fireEvent.click(screen.getByRole("button", { name: "Open conversation" }));
    await waitFor(() => expect(careConversations.open).toHaveBeenCalledWith("synthetic-token", "clinician-two"));
    expect(careConversations.open).toHaveBeenCalledTimes(1);
  });

  it("renders actual sender, clinic and plain text; marks only the displayed last ID", async () => {
    vi.mocked(careConversations.messages).mockResolvedValue({ items: [message("one", "<img src=x onerror=alert(1)>"), message("two", "Newest reply")], next_cursor: "one" });
    render(<CareConversations />);
    expect(await screen.findByText("2 unread")).toBeInTheDocument();
    await select();
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
    // Each message names its sender; the clinic is named once, in the thread header.
    expect(screen.getAllByText(/^Dr. One · Clinician ·/, { selector: "p" }).length).toBeGreaterThan(1);
    expect(screen.queryAllByText(/Clinician · Clinic One/, { selector: "p" })).toHaveLength(0);
    await waitFor(() => expect(careConversations.read).toHaveBeenCalledWith("synthetic-token", thread.id, "two"));
    expect(careConversations.read).not.toHaveBeenCalledWith("synthetic-token", thread.id, "unseen");
  });

  it("keeps body and UUID for an uncertain retry, without automatic resend", async () => {
    vi.mocked(careConversations.send).mockRejectedValueOnce(new TypeError("transport failed"));
    render(<CareConversations />);
    await select();
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), { target: { value: "  My question  " } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText(/Send could not be confirmed/);
    expect(careConversations.send).toHaveBeenCalledTimes(1);
    const first = vi.mocked(careConversations.send).mock.calls[0]!;
    expect(first.slice(0, 3)).toEqual(["synthetic-token", thread.id, "My question"]);
    expect(first[3]).toMatch(/^[0-9a-f-]{36}$/);
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("  My question  ");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(careConversations.send).toHaveBeenCalledTimes(2));
    expect(vi.mocked(careConversations.send).mock.calls[1]).toEqual(first);
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue(""));
  });

  it("retains an uncertain draft and key across thread switches", async () => {
    vi.mocked(careConversations.list).mockResolvedValue([thread, { ...thread, id: "other", clinician_name: "Dr. Two" }]);
    vi.mocked(careConversations.send).mockRejectedValueOnce(new TypeError());
    render(<CareConversations />);
    await select();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText(/Send could not be confirmed/);
    const first = vi.mocked(careConversations.send).mock.calls[0];
    fireEvent.click(screen.getByRole("button", { name: /Dr. Two · Clinic One/ }));
    await screen.findByRole("textbox");
    fireEvent.click(screen.getByRole("button", { name: /Dr. One · Clinic One/ }));
    await screen.findByRole("button", { name: "Retry" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(careConversations.send).toHaveBeenCalledTimes(2));
    expect(vi.mocked(careConversations.send).mock.calls[1]).toEqual(first);
  });

  it("loads older pages with the returned cursor and deduplicates boundary messages", async () => {
    vi.mocked(careConversations.messages)
      .mockResolvedValueOnce({ items: [message("newest", "Newest reply")], next_cursor: "newest" })
      .mockResolvedValueOnce({ items: [message("older", "Earlier reply", "2026-10-08T10:00:00Z"), message("newest", "Newest reply")], next_cursor: null });
    render(<CareConversations />);
    await select();
    fireEvent.click(screen.getByRole("button", { name: "Load older messages" }));
    await screen.findByText("Earlier reply");
    expect(careConversations.messages).toHaveBeenLastCalledWith("synthetic-token", thread.id, "newest");
    expect(screen.getAllByText("Newest reply")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Load older messages" })).not.toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Conversations" }).firstChild).toHaveTextContent("Earlier reply");
    expect(careConversations.read).toHaveBeenCalledWith("synthetic-token", thread.id, "newest");
  });

  it("clears messages and composer on revocation without showing backend details", async () => {
    vi.mocked(careConversations.send).mockRejectedValue({ status: 403, message: "private UUID details" });
    render(<CareConversations />);
    await select();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText("This conversation is unavailable. Refresh conversations.");
    expect(screen.queryByText("Newest reply")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByText(/private UUID/)).not.toBeInTheDocument();
  });

  it("clears account state and ignores late responses from the previous account", async () => {
    let finish!: (value: { items: CareConversationMessage[]; next_cursor: null }) => void;
    vi.mocked(careConversations.messages).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const view = render(<CareConversations />);
    fireEvent.click(await screen.findByRole("button", { name: /Dr. One · Clinic One/ }));
    auth.user = { id: "other-account" }; auth.accessToken = "other-token";
    vi.mocked(careConversations.list).mockResolvedValue([]);
    view.rerender(<CareConversations />);
    await act(async () => { finish({ items: [message("late", "Private previous account")], next_cursor: null }); });
    expect(screen.queryByText("Private previous account")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("localizes the recipient, composer, safety notice and uncertain send in Mexican Spanish", async () => {
    vi.mocked(careConversations.send).mockRejectedValue(new TypeError());
    render(<CareConversations locale="es-MX" />);
    await select();
    expect(screen.getByRole("combobox", { name: "Elegir destinatario" })).toBeInTheDocument();
    expect(screen.getByText(/no se supervisan continuamente/)).toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "Mensaje" }), { target: { value: "Pregunta" } });
    fireEvent.click(screen.getByRole("button", { name: "Enviar mensaje" }));
    await screen.findByText(/No se pudo confirmar el envío/);
    expect(screen.getByRole("button", { name: "Reintentar" })).toBeEnabled();
  });

  it("refreshes a visible selected thread and stops polling while hidden or unmounted", async () => {
    vi.useFakeTimers();
    let view!: ReturnType<typeof render>;
    await act(async () => { view = render(<CareConversations />); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: /Dr. One · Clinic One/ })); });
    vi.mocked(careConversations.messages).mockResolvedValue({ items: [message("newest", "Newest reply"), message("arrived", "New arrival", "2026-10-09T11:00:00Z")], next_cursor: null });
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(screen.getByText("New arrival")).toBeInTheDocument();
    expect(careConversations.read).toHaveBeenLastCalledWith("synthetic-token", thread.id, "arrived");
    const count = vi.mocked(careConversations.messages).mock.calls.length;
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(careConversations.messages).toHaveBeenCalledTimes(count);
    view.unmount();
    visibility.mockRestore();
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(careConversations.messages).toHaveBeenCalledTimes(count);
  });

  it("distinguishes saved sends from refresh failure and never offers to resend the saved message", async () => {
    render(<CareConversations />);
    await select();
    vi.mocked(careConversations.messages).mockRejectedValue(new TypeError());
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "My question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText(/Message saved. Could not refresh/);
    expect(screen.getByRole("textbox")).toHaveValue("");
    expect(careConversations.send).toHaveBeenCalledTimes(1);
  });

  it("pauses reads and polling while the conversation view is hidden and retains the pending UUID", async () => {
    vi.mocked(careConversations.send).mockRejectedValueOnce(new TypeError());
    const view = render(<CareConversations />);
    await select();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText(/Send could not be confirmed/);
    const first = vi.mocked(careConversations.send).mock.calls[0];
    view.rerender(<CareConversations visible={false} />);
    const reads = vi.mocked(careConversations.read).mock.calls.length;
    const loads = vi.mocked(careConversations.messages).mock.calls.length;
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(careConversations.messages).toHaveBeenCalledTimes(loads);
    expect(careConversations.read).toHaveBeenCalledTimes(reads);
    view.rerender(<CareConversations visible />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(careConversations.send).toHaveBeenCalledTimes(2));
    expect(vi.mocked(careConversations.send).mock.calls[1]).toEqual(first);
  });

  it("presents assigned patients in the clinician inbox and does not permit blank messages", async () => {
    render(<CareConversations audience="clinician" />);
    fireEvent.click(await screen.findByRole("button", { name: /Synthetic Patient · Clinic One/ }));
    await screen.findByText("Newest reply");
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "   " } });
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    expect(screen.getByRole("textbox")).toHaveAttribute("maxlength", "4000");
  });

  it("polls the visible inbox without resetting selection, draft or loading the whole screen", async () => {
    vi.useFakeTimers();
    let view!: ReturnType<typeof render>;
    await act(async () => { view = render(<CareConversations />); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: /Dr. One · Clinic One/ })); });
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Unsent draft" } });
    vi.mocked(careConversations.list).mockResolvedValue([thread, { ...thread, id: "second", clinician_name: "Dr. Two", last_message_preview: "Inactive thread arrival", unread_count: 3 }]);
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(screen.getByText("Inactive thread arrival")).toBeInTheDocument();
    expect(screen.getByText("3 unread")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Dr. One · Clinic One/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("textbox")).toHaveValue("Unsent draft");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    const calls = vi.mocked(careConversations.list).mock.calls.length;
    view.rerender(<CareConversations visible={false} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(careConversations.list).toHaveBeenCalledTimes(calls);
    view.rerender(<CareConversations visible />);
    await act(async () => { await Promise.resolve(); });
    const visibleCalls = vi.mocked(careConversations.list).mock.calls.length;
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(careConversations.list).toHaveBeenCalledTimes(visibleCalls);
    visibility.mockRestore();
  });

  it("refreshes server unread counts after read marking and preserves concurrent unseen arrivals", async () => {
    let finishRead!: (value: { read_at: string }) => void;
    vi.mocked(careConversations.read).mockReturnValue(new Promise((resolve) => { finishRead = resolve; }));
    render(<CareConversations />);
    await select();
    vi.mocked(careConversations.list).mockResolvedValue([{ ...thread, unread_count: 1, last_message_preview: "Concurrent unseen arrival" }]);
    await act(async () => { finishRead({ read_at: "2026-10-09T11:00:00Z" }); });
    expect(await screen.findByText("1 unread")).toBeInTheDocument();
    expect(screen.getByText("Concurrent unseen arrival")).toBeInTheDocument();
    expect(careConversations.read).toHaveBeenCalledWith("synthetic-token", thread.id, "newest");
    expect(careConversations.read).not.toHaveBeenCalledWith("synthetic-token", thread.id, "unseen-arrival");
    expect(screen.queryByText("0 unread")).not.toBeInTheDocument();
  });

  it("ignores an older inbox poll that resolves after a deferred read completes", async () => {
    let finishPoll!: (value: CareConversation[]) => void;
    let finishRead!: (value: { read_at: string }) => void;
    vi.mocked(careConversations.read).mockReturnValue(new Promise((resolve) => { finishRead = resolve; }));
    const view = render(<CareConversations />);
    await select();
    vi.mocked(careConversations.list).mockReturnValueOnce(new Promise((resolve) => { finishPoll = resolve; }));
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    vi.mocked(careConversations.list).mockResolvedValue([{ ...thread, unread_count: 1 }]);
    await act(async () => { finishRead({ read_at: "2026-10-09T11:00:00Z" }); });
    expect(screen.getByText("1 unread")).toBeInTheDocument();
    await act(async () => { finishPoll([{ ...thread, unread_count: 9 }]); });
    expect(screen.queryByText("9 unread")).not.toBeInTheDocument();
    view.unmount();
  });

  it("aborts a deferred inbox poll on send and rejects its late preview/unread update", async () => {
    let finishPoll!: (value: CareConversation[]) => void;
    render(<CareConversations />);
    await select();
    vi.mocked(careConversations.list).mockReturnValueOnce(new Promise((resolve) => { finishPoll = resolve; }));
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    const oldSignal = vi.mocked(careConversations.list).mock.calls.at(-1)![1]!;
    vi.mocked(careConversations.list).mockResolvedValue([{ ...thread, unread_count: 1, last_message_preview: "My question" }]);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "My question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue(""));
    expect(oldSignal.aborted).toBe(true);
    await screen.findByText("1 unread");
    await act(async () => { finishPoll([{ ...thread, unread_count: 9, last_message_preview: "Stale preview" }]); });
    expect(screen.queryByText("Stale preview")).not.toBeInTheDocument();
    expect(screen.queryByText("9 unread")).not.toBeInTheDocument();
    expect(screen.getByText("My question")).toBeInTheDocument();
  });

  it("polls current recipients, clears a revoked choice and offers new assignments without losing the selected draft", async () => {
    vi.useFakeTimers();
    await act(async () => { render(<CareConversations />); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: /Dr. One · Clinic One/ })); });
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Draft" } });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "clinician-two" } });
    vi.mocked(careConversations.recipients).mockResolvedValue([
      { id: "clinician-one", name: "Dr. One", clinic_name: "Clinic One", role: "clinician" },
      { id: "clinician-three", name: "Dr. Three", clinic_name: "Clinic Three", role: "clinician" },
    ]);
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(screen.getByRole("combobox")).toHaveValue("");
    expect(screen.queryByRole("option", { name: /Dr. Two/ })).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: /Dr. Three/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open conversation" })).toBeDisabled();
    expect(screen.getByRole("textbox")).toHaveValue("Draft");
    expect(screen.getByRole("button", { name: /Dr. One · Clinic One/ })).toHaveAttribute("aria-pressed", "true");
  });

  it.each(["en-US", "es-MX"] as const)("requires explicit confirmation before preparing a new key after a definitive mismatch (%s)", async (locale) => {
    const spanish = locale === "es-MX";
    vi.mocked(careConversations.send).mockRejectedValueOnce({
      status: 422, details: { error: { code: "MESSAGE_IDEMPOTENCY_MISMATCH" } },
    });
    render(<CareConversations locale={locale} />);
    await select();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "My question" } });
    fireEvent.click(screen.getByRole("button", { name: spanish ? "Enviar mensaje" : "Send message" }));
    await screen.findByText(spanish ? /El reintento fue rechazado/ : /The retry was rejected/);
    const first = vi.mocked(careConversations.send).mock.calls[0]!;
    expect(screen.getByRole("textbox")).toHaveValue("My question");
    expect(screen.getByRole("textbox")).toBeDisabled();
    expect(screen.getByRole("button", { name: spanish ? "Reintentar" : "Retry" })).toBeDisabled();
    const prepare = spanish ? "Preparar un nuevo envío" : "Prepare a new send";
    fireEvent.click(screen.getByRole("button", { name: prepare }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent(spanish ? /El mensaje anterior puede ya existir/ : /The previous message may already exist/);
    fireEvent.click(screen.getByRole("button", { name: spanish ? "Cancelar" : "Cancel" }));
    expect(screen.getByRole("textbox")).toBeDisabled();
    expect(careConversations.send).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: prepare }));
    fireEvent.click(screen.getByRole("button", { name: spanish ? "Confirmar: preparar un nuevo envío" : "Confirm: prepare a new send" }));
    expect(screen.getByRole("textbox")).toBeEnabled();
    expect(careConversations.send).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: spanish ? "Enviar mensaje" : "Send message" }));
    await waitFor(() => expect(careConversations.send).toHaveBeenCalledTimes(2));
    const second = vi.mocked(careConversations.send).mock.calls[1]!;
    expect(second.slice(0, 3)).toEqual(first.slice(0, 3));
    expect(second[3]).not.toBe(first[3]);
  });

  it("preserves text and permits editing after a definitive invalid request without silently resending", async () => {
    vi.mocked(careConversations.send).mockRejectedValueOnce({
      status: 422, details: { error: { code: "VALIDATION_ERROR" } },
    });
    render(<CareConversations />);
    await select();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await screen.findByText(/The message was rejected. Your text is preserved/);
    expect(screen.getByRole("textbox")).toHaveValue("Question");
    expect(screen.getByRole("textbox")).toBeEnabled();
    expect(careConversations.send).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Edited question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(careConversations.send).toHaveBeenCalledTimes(2));
    expect(vi.mocked(careConversations.send).mock.calls[1]![2]).toBe("Edited question");
  });
});
