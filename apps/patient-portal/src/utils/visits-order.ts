import { AppointmentStatus, type Appointment } from "@/types";

export function isUpcomingVisit(visit: Appointment, now: number): boolean {
  return (
    (visit.status === AppointmentStatus.CONFIRMED ||
      visit.status === AppointmentStatus.SCHEDULED) &&
    Date.parse(visit.scheduledAt) >= now
  );
}

const UNCHOSEN_STATUSES: string[] = [
  AppointmentStatus.PROPOSED,
  AppointmentStatus.WITHDRAWN,
  AppointmentStatus.DECLINED,
  AppointmentStatus.ALTERNATIVE_REQUESTED,
  AppointmentStatus.EXPIRED,
];

/**
 * An offered time that was withdrawn only because the patient chose another time
 * of the same offer. It is not a visit of its own, so the patient list omits it.
 */
export function isUnchosenOfferTime(
  visit: Appointment,
  visits: Appointment[],
): boolean {
  return (
    visit.status === AppointmentStatus.WITHDRAWN &&
    Boolean(visit.proposalGroupId) &&
    visits.some(
      (other) =>
        other.id !== visit.id &&
        other.proposalGroupId === visit.proposalGroupId &&
        !UNCHOSEN_STATUSES.includes(other.status),
    )
  );
}

/** Invalid timestamps remain visible after valid visits, never as upcoming. */
export function orderVisits(
  visits: Appointment[],
  direction: "ascending" | "descending",
): Appointment[] {
  return [...visits].sort((left, right) => {
    const leftTime = Date.parse(left.scheduledAt);
    const rightTime = Date.parse(right.scheduledAt);
    if (!Number.isFinite(leftTime)) return Number.isFinite(rightTime) ? 1 : 0;
    if (!Number.isFinite(rightTime)) return -1;
    return direction === "ascending"
      ? leftTime - rightTime
      : rightTime - leftTime;
  });
}
