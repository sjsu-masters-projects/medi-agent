/**
 * Shared TypeScript types used by both portals.
 * Intended to mirror backend Pydantic schemas in `backend/src/app/models/`.
 * Sync is maintained via project process/tooling outside this file; keep both
 * sides aligned when changing models or API contracts.
 */

import type { CareTeamFilterOption, PlanOwner } from "./care-team-plans";

// ── Enums (match backend StrEnum values) ──────────

export const Locale = { EN_US: "en-US", ES_MX: "es-MX" } as const;
export type Locale = (typeof Locale)[keyof typeof Locale];

export const DEFAULT_LOCALE: Locale = Locale.EN_US;
export const SUPPORTED_LOCALES = [Locale.EN_US, Locale.ES_MX] as const satisfies readonly Locale[];

const LOCALE_VALUES = new Set<Locale>(Object.values(Locale));
// Keys are matched after normalizeLocale lowercases input and maps "_" to "-",
// so the lowercase canonical tags are needed for inputs such as "en_US" or "ES-mx".
const LOCALE_ALIASES: Record<string, Locale> = {
    en: Locale.EN_US,
    "en-us": Locale.EN_US,
    es: Locale.ES_MX,
    "es-mx": Locale.ES_MX,
};

export function isLocale(value: unknown): value is Locale {
    return typeof value === "string" && LOCALE_VALUES.has(value as Locale);
}

export function normalizeLocale(
    value: unknown,
    fallback: Locale = DEFAULT_LOCALE,
): Locale {
    if (isLocale(value)) {
        return value;
    }

    if (typeof value !== "string") {
        return fallback;
    }

    const normalized = value.trim().toLowerCase().replaceAll("_", "-");
    return LOCALE_ALIASES[normalized] ?? fallback;
}

export interface LocaleMetadata {
    badgeLabel: string;
    displayName: string;
    selectorLabel: string;
    tag: Locale;
}

export const LOCALE_METADATA: Record<Locale, LocaleMetadata> = {
    [Locale.EN_US]: {
        badgeLabel: "EN-US",
        displayName: "English (US)",
        selectorLabel: "EN",
        tag: Locale.EN_US,
    },
    [Locale.ES_MX]: {
        badgeLabel: "ES-MX",
        displayName: "Español (México)",
        selectorLabel: "ES",
        tag: Locale.ES_MX,
    },
};

export function getLocaleMetadata(value: unknown): LocaleMetadata {
    return LOCALE_METADATA[normalizeLocale(value)];
}

export function getLocaleLabel(value: unknown): string {
    return getLocaleMetadata(value).displayName;
}

export function getLocaleSelectorLabel(value: unknown): string {
    return getLocaleMetadata(value).selectorLabel;
}

export function getLocaleBadgeLabel(value: unknown): string {
    return getLocaleMetadata(value).badgeLabel;
}

export interface LocaleResourceMap<T> {
    default: T;
    [locale: string]: T | undefined;
}

export function resolveLocaleResource<T>(
    value: unknown,
    resources: LocaleResourceMap<T>,
): T {
    const locale = normalizeLocale(value);
    const [baseLanguage] = locale.split("-");
    const candidates = [locale, baseLanguage, DEFAULT_LOCALE];

    for (const candidate of candidates) {
        const match = resources[candidate];
        if (typeof match !== "undefined") {
            return match;
        }
    }

    return resources.default;
}

export function isSpanishLocale(value: unknown): boolean {
    return normalizeLocale(value) === Locale.ES_MX;
}

// Backward-compatible aliases while the codebase transitions from language to locale naming.
/** @deprecated Use {@link Locale} (`Locale.EN_US` / `Locale.ES_MX`). */
export const Language = { EN: Locale.EN_US, ES: Locale.ES_MX } as const;
/** @deprecated Use {@link Locale}. */
export type Language = Locale;
/** @deprecated Use {@link isLocale}. */
export const isLanguage = isLocale;
/** @deprecated Use {@link normalizeLocale}. */
export const normalizeLanguage = normalizeLocale;
/** @deprecated Use {@link isSpanishLocale}. */
export const isSpanishLanguage = isSpanishLocale;

export const Gender = { MALE: "male", FEMALE: "female", OTHER: "other", PREFER_NOT_TO_SAY: "prefer_not_to_say" } as const;
export type Gender = (typeof Gender)[keyof typeof Gender];

export const ClinicianRole = { PROVIDER: "provider", ADMIN: "admin", NURSE: "nurse" } as const;
export type ClinicianRole = (typeof ClinicianRole)[keyof typeof ClinicianRole];

export const CareTeamStatus = { ACTIVE: "active", INACTIVE: "inactive", TRANSFERRED: "transferred" } as const;
export type CareTeamStatus = (typeof CareTeamStatus)[keyof typeof CareTeamStatus];

export const DocumentParseStatus = {
    NONE: "none",
    PENDING: "pending",
    PROCESSING: "processing",
    COMPLETED: "completed",
    DUPLICATE: "duplicate",
    FAILED: "failed",
    NEEDS_OCR: "needs_ocr",
    NEEDS_EVIDENCE_REVIEW: "needs_evidence_review",
} as const;
export type DocumentParseStatus = (typeof DocumentParseStatus)[keyof typeof DocumentParseStatus];

export const DocumentReviewStatus = {
    PENDING: "pending",
    APPROVED: "approved",
    REJECTED: "rejected",
} as const;
export type DocumentReviewStatus = (typeof DocumentReviewStatus)[keyof typeof DocumentReviewStatus];

export const DocumentType = {
    LAB_REPORT: "lab_report", DISCHARGE_SUMMARY: "discharge_summary", PRESCRIPTION: "prescription",
    DIAGNOSTIC_REPORT: "diagnostic_report", INSURANCE: "insurance", REFERRAL: "referral", OTHER: "other",
} as const;
export type DocumentType = (typeof DocumentType)[keyof typeof DocumentType];

const DOCUMENT_TYPE_LABELS: Record<DocumentType, LocaleResourceMap<string>> = {
    [DocumentType.LAB_REPORT]: {
        default: "lab report",
        "en-US": "lab report",
        "es-MX": "reporte de laboratorio",
    },
    [DocumentType.DISCHARGE_SUMMARY]: {
        default: "discharge summary",
        "en-US": "discharge summary",
        "es-MX": "resumen de alta",
    },
    [DocumentType.PRESCRIPTION]: {
        default: "prescription",
        "en-US": "prescription",
        "es-MX": "receta médica",
    },
    [DocumentType.DIAGNOSTIC_REPORT]: {
        default: "diagnostic report",
        "en-US": "diagnostic report",
        "es-MX": "reporte diagnóstico",
    },
    [DocumentType.INSURANCE]: {
        default: "insurance document",
        "en-US": "insurance document",
        "es-MX": "documento de seguro",
    },
    [DocumentType.REFERRAL]: {
        default: "referral",
        "en-US": "referral",
        "es-MX": "referencia",
    },
    [DocumentType.OTHER]: {
        default: "medical record",
        "en-US": "medical record",
        "es-MX": "documento médico",
    },
};

export function getDocumentTypeLabel(
    documentType: DocumentType,
    locale: unknown = DEFAULT_LOCALE,
): string {
    return resolveLocaleResource(locale, DOCUMENT_TYPE_LABELS[documentType]);
}

export const DocumentVisibility = { ALL_PROVIDERS: "all_providers", SPECIFIC_PROVIDER: "specific_provider" } as const;
export type DocumentVisibility = (typeof DocumentVisibility)[keyof typeof DocumentVisibility];

export const UploaderRole = { PATIENT: "patient", CLINICIAN: "clinician" } as const;
export type UploaderRole = (typeof UploaderRole)[keyof typeof UploaderRole];

export const PortalUserRole = { PATIENT: "patient", CLINICIAN: "clinician" } as const;
export type PortalUserRole = (typeof PortalUserRole)[keyof typeof PortalUserRole];

export const MedicationRoute = {
    ORAL: "oral", TOPICAL: "topical", IV: "iv", IM: "im",
    SUBCUTANEOUS: "subcutaneous", INHALED: "inhaled", OTHER: "other",
} as const;
export type MedicationRoute = (typeof MedicationRoute)[keyof typeof MedicationRoute];

export const ObligationType = { DIET: "diet", EXERCISE: "exercise", CUSTOM: "custom" } as const;
export type ObligationType = (typeof ObligationType)[keyof typeof ObligationType];

export const AdherenceTargetType = { MEDICATION: "medication", OBLIGATION: "obligation" } as const;
export type AdherenceTargetType = (typeof AdherenceTargetType)[keyof typeof AdherenceTargetType];

export const AdherenceStatus = { TAKEN: "taken", COMPLETED: "completed", SKIPPED: "skipped", MISSED: "missed" } as const;
export type AdherenceStatus = (typeof AdherenceStatus)[keyof typeof AdherenceStatus];

export const FeedTaskType = { MEDICATION: "medication", OBLIGATION: "obligation" } as const;
export type FeedTaskType = (typeof FeedTaskType)[keyof typeof FeedTaskType];

export const FeedTaskStatus = {
    PENDING: "pending",
    COMPLETED: "completed",
    SKIPPED: "skipped",
    MISSED: "missed",
} as const;
export type FeedTaskStatus = (typeof FeedTaskStatus)[keyof typeof FeedTaskStatus];

export const NaranjoCausality = { DEFINITE: "Definite", PROBABLE: "Probable", POSSIBLE: "Possible", DOUBTFUL: "Doubtful" } as const;
export type NaranjoCausality = (typeof NaranjoCausality)[keyof typeof NaranjoCausality];

export const ADRStatus = { DRAFT: "draft", REVIEWED: "reviewed", SUBMITTED: "submitted", DISMISSED: "dismissed" } as const;
export type ADRStatus = (typeof ADRStatus)[keyof typeof ADRStatus];

export const MedWatchStatus = { DRAFT: "draft", REVIEWED: "reviewed", SUBMITTED: "submitted" } as const;
export type MedWatchStatus = (typeof MedWatchStatus)[keyof typeof MedWatchStatus];

export const AppointmentType = {
    FOLLOW_UP: "follow_up", INITIAL: "initial", ROUTINE: "routine", URGENT: "urgent", PRE_OP: "pre_op",
} as const;
export type AppointmentType = (typeof AppointmentType)[keyof typeof AppointmentType];

export const AppointmentStatus = {
    PROPOSED: "proposed", CONFIRMED: "confirmed", SCHEDULED: "scheduled", DECLINED: "declined",
    ALTERNATIVE_REQUESTED: "alternative_requested", WITHDRAWN: "withdrawn", EXPIRED: "expired",
    COMPLETED: "completed", CANCELLED: "cancelled", NO_SHOW: "no_show",
} as const;
export type AppointmentStatus = (typeof AppointmentStatus)[keyof typeof AppointmentStatus];

export const ChatRole = { USER: "user", ASSISTANT: "assistant", SYSTEM: "system", CLINICIAN: "clinician" } as const;
export type ChatRole = (typeof ChatRole)[keyof typeof ChatRole];

export const NotificationType = {
    MED_REMINDER: "med_reminder", MISSED_DOSE: "missed_dose", APPOINTMENT: "appointment",
    DOCTOR_MESSAGE: "doctor_message", ADR_ALERT: "adr_alert", OBLIGATION_REMINDER: "obligation_reminder",
} as const;
export type NotificationType = (typeof NotificationType)[keyof typeof NotificationType];

export const MessageChannel = { IN_APP: "in_app", EMAIL: "email" } as const;
export type MessageChannel = (typeof MessageChannel)[keyof typeof MessageChannel];

export const AllergySeverity = { MILD: "mild", MODERATE: "moderate", SEVERE: "severe" } as const;
export type AllergySeverity = (typeof AllergySeverity)[keyof typeof AllergySeverity];


// ── API Envelopes ─────────────────────────────────

export interface ApiErrorResponse {
    error: { code: string; message: string };
}

export interface PaginatedResponse<T> {
    data: T[];
    nextCursor: string | null;
    hasMore: boolean;
    totalCount?: number;
}


// ── Domain Types ──────────────────────────────────

export interface Patient {
    id: string;
    email: string;
    firstName: string;
    lastName: string;
    dateOfBirth: string;
    gender?: Gender;
    preferredLanguage: Language;
    timezone?: string;
    phone?: string;
    avatarUrl?: string;
    createdAt: string;
    updatedAt?: string;
}

export interface Clinician {
    id: string;
    email: string;
    firstName: string;
    lastName: string;
    specialty: string;
    clinicName: string;
    npiNumber?: string;
    role: ClinicianRole;
    avatarUrl?: string;
    createdAt: string;
    updatedAt?: string;
}

export interface CareTeamMember {
    id: string;
    patientId: string;
    clinicianId: string;
    clinicianFirstName: string;
    clinicianLastName: string;
    role: string;
    specialtyContext?: string;
    clinicName?: string;
    status: CareTeamStatus;
    createdAt: string;
}

export type ReminderDayOfWeek =
    | "monday"
    | "tuesday"
    | "wednesday"
    | "thursday"
    | "friday"
    | "saturday"
    | "sunday";

export interface ReminderSchedule {
    id: string;
    patientId: string;
    targetType: AdherenceTargetType;
    targetId: string;
    timezone: string;
    timesOfDay: string[];
    daysOfWeek: ReminderDayOfWeek[];
    isEnabled: boolean;
    createdAt: string;
    updatedAt?: string;
}

export interface ReminderGuidance {
    supportsAutomaticReminders: boolean;
    recommendedTimesPerDay?: number | null;
    recommendedDaysPerWeek?: number | null;
    requiredDaysOfWeek?: ReminderDayOfWeek[] | null;
    guidanceText?: string | null;
}

export interface ReminderTarget {
    targetType: AdherenceTargetType;
    targetId: string;
    name: string;
    description?: string;
    frequency: string;
    providerName?: string;
    reminderSchedule?: ReminderSchedule | null;
    guidance: ReminderGuidance;
    /** See FeedTask.contentLocale. */
    contentLocale?: Locale;
}

export interface Medication {
    id: string;
    patientId: string;
    name: string;
    genericName?: string;
    rxcui?: string;
    dosage: string;
    frequency: string;
    route: MedicationRoute;
    prescribedByCareTeamId?: string;
    prescribedByName?: string;
    startDate?: string;
    endDate?: string;
    instructions?: string;
    sourceDocumentId?: string;
    isActive: boolean;
    reminderSchedule?: ReminderSchedule | null;
    createdAt: string;
}

export interface Obligation {
    id: string;
    patientId: string;
    obligationType: ObligationType;
    description: string;
    frequency: string;
    notes?: string;
    setByCareTeamId?: string;
    isActive: boolean;
    reminderSchedule?: ReminderSchedule | null;
    createdAt: string;
}

export interface Document {
    id: string;
    patientId: string;
    uploadedBy: string;
    uploadedByRole: UploaderRole;
    documentType: DocumentType;
    fileName: string;
    fileUrl: string;
    mimeType: string;
    fileSizeBytes: number;
    parsed: boolean;
    aiSummary?: string;
    /** Short list title per locale, drafted from the summary; fileName stays the source. */
    displayTitle?: Partial<Record<Locale, string>>;
    parseStatus: DocumentParseStatus;
    parseFailureCode?: string;
    parseAttempts: number;
    summaryStatus?: string;
    summaryFailureCode?: string;
    sourceClinic?: string;
    visibility: DocumentVisibility;
    reviewStatus?: DocumentReviewStatus;
    reviewedBy?: string;
    reviewedAt?: string;
    reviewNote?: string;
    createdAt: string;
}

export interface DocumentReviewer {
    id: string;
    firstName?: string;
    lastName?: string;
}

export interface ClinicianPatientDocument {
    id: string;
    fileName: string;
    /** Short list title per locale; fileName stays the source identity. */
    displayTitle?: Partial<Record<Locale, string>>;
    documentType: DocumentType;
    parseStatus: DocumentParseStatus | string;
    parseFailureCode?: string;
    parseAttempts?: number;
    aiSummary?: string;
    /** Lifecycle of the optional patient explanation, independent of parseStatus. */
    summaryStatus?: string;
    summaryFailureCode?: string;
    summaryAttempts?: number;
    summaryNextAttemptAt?: string;
    createdAt: string;
    uploadedByRole: UploaderRole;
    clinicianAnnotation?: string;
    reviewStatus?: DocumentReviewStatus;
    reviewedBy?: string;
    reviewedAt?: string;
    reviewNote?: string;
    reviewer?: DocumentReviewer | null;
    /** PLAN-002: "unrouted" means the patient chose "Not sure"; a care team must claim it. */
    routingState?: "routed" | "unrouted";
    careTeamId?: string | null;
}

export interface DocumentReviewQueueItem {
    id: string;
    patientId: string;
    patientFirstName: string;
    patientLastName: string;
    fileName: string;
    /** Short list title per locale; fileName stays the source identity. */
    displayTitle?: Partial<Record<Locale, string>>;
    documentType: DocumentType;
    parseStatus: DocumentParseStatus | string;
    parseFailureCode?: string;
    parseAttempts?: number;
    aiSummary?: string;
    summaryStatus?: string;
    summaryFailureCode?: string;
    summaryAttempts?: number;
    summaryNextAttemptAt?: string;
    sourceClinic?: string;
    createdAt: string;
    uploadedByRole: UploaderRole;
    reviewStatus: DocumentReviewStatus;
    /** PLAN-002: an unrouted ("Not sure") upload cannot be approved or rejected until claimed. */
    needsClaim?: boolean;
    claimableCareTeamIds?: string[];
    careTeamId?: string | null;
}

export interface AdherenceLog {
    id: string;
    patientId: string;
    targetType: AdherenceTargetType;
    targetId: string;
    status: AdherenceStatus;
    scheduledTime?: string;
    notes?: string;
    loggedAt: string;
}

export interface AdherenceStats {
    patientId: string;
    overallScore: number;
    medicationScore: number;
    obligationScore: number;
    currentStreakDays: number;
    periodDays: number;
    totalExpected: number;
    totalCompleted: number;
}

export interface FeedProvider {
    id: string;
    name: string;
    specialty: string;
    clinicName: string;
}

export interface FeedCarePlanProvenance {
    versionNumber: number;
    category: string;
    effectiveStartDate?: string;
    effectiveEndDate?: string;
}

export interface FeedTask {
    id: string;
    type: FeedTaskType;
    targetId: string;
    name: string;
    description?: string;
    frequency: string;
    scheduledTime?: string;
    scheduledAt?: string;
    status: FeedTaskStatus;
    completedAt?: string;
    requiresScheduleConfiguration?: boolean;
    /** Taken only when needed (PRN): shown apart from the daily tasks and never counted as missed. */
    asNeeded?: boolean;
    /** An ongoing instruction ("Always", "Any time"): shown apart, nothing to check off. */
    standingInstruction?: boolean;
    provider?: FeedProvider;
    carePlanItemId?: string;
    carePlan?: FeedCarePlanProvenance;
    /** Language of the name and description, when known. Approved plans match the
     * patient's language; an older single-language record may not. */
    contentLocale?: Locale;
    /** PLAN-002: the care team that owns the activity. Absent on a single-owner feed from an older server. */
    planOwner?: PlanOwner | null;
    /** Every owner when identical activities of several plans are one combined entry. */
    planOwners?: PlanOwner[];
    /** The underlying activity ids of a combined entry (its own id first). */
    combinedItemIds?: string[];
}

export interface FeedSummary {
    total: number;
    completed: number;
    pending: number;
    skipped: number;
    missed: number;
}

export interface TodayFeedResponse {
    date: string;
    timezone: string;
    tasks: FeedTask[];
    summary: FeedSummary;
    /** PLAN-002: one option per owning care team (and the shared "unowned" bucket). */
    careTeamFilters?: CareTeamFilterOption[];
    /** True when no care team is active and an activity has lost its owner. */
    contactClinic?: boolean;
}

export interface SymptomReport {
    id: string;
    patientId: string;
    symptom: string;
    severity: number | null;
    confirmationState?: "legacy_unconfirmed" | "patient_confirmed";
    confirmedAt?: string;
    confirmedSummary?: string;
    /** Patient-confirmed testimony, not a canonical/approved medication. */
    reportedProduct?: { name: string; concern: boolean | null };
    onset?: string;
    duration?: string;
    relatedMedicationId?: string;
    relatedMedicationName?: string;
    bodyArea?: string;
    aiAssessment?: string;
    flaggedForAdr: boolean;
    notes?: string;
    createdAt: string;
}

export interface ADRAssessment {
    id: string;
    patientId: string;
    symptomReportId: string;
    suspectMedicationId: string;
    suspectMedicationName: string;
    naranjoScore: number;
    causality: NaranjoCausality;
    naranjoAnswers: Record<string, "yes" | "no" | "do_not_know">;
    naranjoAssessment: Record<string, unknown>;
    evidence: Array<{ question: string; answer: string; evidence?: string }>;
    thinkingChain?: string;
    status: ADRStatus;
    reviewedBy?: string;
    reviewedAt?: string;
    dismissReason?: string;
    createdAt: string;
}

export interface MedWatchDraft {
    id: string;
    adrAssessmentId: string;
    patientId: string;
    formData: Record<string, unknown>;
    deIdentified: boolean;
    status: MedWatchStatus;
    submittedAt?: string;
    createdAt: string;
}

export interface Appointment {
    id: string;
    patientId: string;
    careTeamId: string;
    clinicianName?: string;
    /** The clinic of the clinician's care-team link (clinician lists only). */
    clinicId?: string;
    clinicName?: string;
    scheduledAt: string;
    durationMinutes: number;
    appointmentType: AppointmentType;
    location?: string;
    reason?: string;
    /** Patient reads: the clinician-confirmed wording of `reason` in the patient's language. */
    reasonTranslation?: string;
    reasonTranslationLocale?: Locale;
    reasonTranslationModelId?: string;
    /** The language `reason` was written in, when it is clear. */
    reasonLocale?: Locale;
    notes?: string;
    status: AppointmentStatus;
    patientNote?: string;
    proposalGroupId?: string;
    proposalExpiresAt?: string;
    sourceDocumentId?: string;
    /** Set when a clinician cancelled the visit (a patient's own cancel leaves it empty). */
    cancelledBy?: "patient" | "clinician";
    cancelReasonCode?: "clinician_unavailable" | "clinic_closed" | "patient_request" | "scheduling_error" | "other";
    cancelReason?: string;
    cancelledAt?: string;
    createdAt: string;
}

export interface ChatMessage {
    id: string;
    patientId: string;
    content: string;
    role: ChatRole;
    intent?: string;
    language: Language;
    audioUrl?: string;
    createdAt: string;
}

export interface ChatAppointmentProposal {
    proposalId: string;
    patientId: string;
    careTeamId?: string;
    clinicianName?: string;
    reason?: string;
    nextStep: string;
}

export interface Notification {
    id: string;
    patientId: string;
    notificationType: NotificationType;
    title: string;
    body: string;
    actionUrl?: string;
    isRead: boolean;
    createdAt: string;
}

export interface Condition {
    id: string;
    patientId: string;
    name: string;
    icd10Code?: string;
    status: string;
    notes?: string;
    createdAt: string;
}

export interface Allergy {
    id: string;
    patientId: string;
    allergen: string;
    reaction?: string;
    severity: AllergySeverity;
    createdAt: string;
}

export interface ClinicianMessage {
    id: string;
    clinicianId: string;
    patientId: string;
    channel: MessageChannel;
    subject?: string;
    body: string;
    isRead: boolean;
    createdAt: string;
    /** The confirmed symptom report a hand-off message is about; absent for other messages. */
    symptomReportId?: string | null;
}

// ── Patient Summary (clinician dashboard view) ────

export interface PatientSummary {
    id: string;
    firstName: string;
    lastName: string;
    riskLevel: "low" | "medium" | "high";
    adherenceScore: number;
    activeMedCount: number;
    lastActivity: string;
    openAdrCount: number;
}

/** Patient-private form state; never persisted in the shared chat transcript. */
export interface IntakeQuestion {
    id: string;
    wording: Record<Locale, string>;
    answer_type: "text" | "rating" | "boolean" | "product";
}
export interface IntakeAnswer {
    question_id: string;
    state: "answered" | "unknown" | "declined" | "not_asked" | "not_applicable";
    value: string | number | boolean | Record<string, string | boolean> | null;
    wording: string;
    locale: Locale;
    captured_at?: string;
    /** Stamped by the server on new answers; absent on older answers. */
    provenance?: "patient_typed" | "patient_spoken" | "patient_message_confirmed" | "record_confirmed" | null;
    origin?: { kind: "suggestion" } | { kind: "record"; medication_ids: string[]; patient_added: boolean } | null;
}
/** One of the patient's active medications, labelled in the draft locale. */
export interface IntakeMedicationOption {
    id: string;
    name: string;
    label: string;
}
/** One answer in a grouped submit; a record origin is rebuilt by the server from current medications. */
export interface IntakeBatchItem {
    question_id: string;
    state: "answered" | "unknown" | "declined";
    value?: IntakeAnswer["value"];
    wording?: string;
    input_mode?: "form" | "voice";
    origin?: { kind: "suggestion" } | { kind: "record"; medication_ids: string[]; addition?: string };
}
export interface SymptomIntake {
    intake_id: string;
    status: "collecting" | "ready_for_confirmation" | "confirmed" | "cancelled" | "interrupted_safety";
    revision: number;
    locale: Locale;
    timezone: string;
    timezone_fallback: boolean;
    answers: Record<string, IntakeAnswer>;
    suggestions?: Record<string, string | number>;
    medications?: IntakeMedicationOption[];
    existing_draft?: boolean;
    review_requested?: boolean;
    questions?: IntakeQuestion[];
    current_question: IntakeQuestion | null;
    progress?: { resolved: number; budget: number };
    library_available: boolean;
    can_review: boolean;
    can_confirm: boolean;
    preview_hash?: string | null;
    preview?: { schema_version: string; answers: Record<string, IntakeAnswer>;
        context: { purpose: string; version: string; medications: Array<Record<string, unknown>>;
            facts: Array<Record<string, unknown>>; excerpts: Array<Record<string, unknown>> };
        summary: string; products_from_list_only?: boolean; source_message_id: string; session_id: string;
        selection?: Record<string, { state: "not_asked" | "not_applicable"; reason: string }> } | null;
    confirmed_report_id?: string | null;
    safety?: { response_text: string; safety_rule: string; rule_version: string };
    persistence_status?: "saved" | "uncertain";
}
export * from "./care-team-plans";
