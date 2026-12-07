"use client";

import { useState } from "react";
import type { VisitsCopy } from "@/content/visits-copy";
import type { Appointment, Locale } from "@/types";
import { getConversationCopy } from "../../../../../packages/shared/src/utils/care-conversations";
import { TranslationNote } from "./translation-note";

/**
 * The clinician's note on a visit, in the patient's language when the care team confirmed a
 * translation of it. The original stays one tap away. An older note with no translation is shown
 * as written, with a label saying which language it is in.
 */
export function VisitReason({
  visit,
  locale,
  copy,
}: {
  visit: Appointment;
  locale: Locale;
  copy: VisitsCopy;
}) {
  const [showOriginal, setShowOriginal] = useState(false);
  if (!visit.reason) return null;
  const words = getConversationCopy(locale);
  // Only wording in the patient's own language is ever the main text.
  const translated = visit.reasonTranslation && visit.reasonTranslationLocale === locale;
  if (!translated) {
    const label =
      visit.reasonLocale && visit.reasonLocale !== locale
        ? visit.reasonLocale === "es-MX"
          ? copy.writtenInSpanish
          : copy.writtenInEnglish
        : null;
    return (
      <>
        <span className="block">{visit.reason}</span>
        {label ? <span className="mt-0.5 block text-xs text-muted">{label}</span> : null}
      </>
    );
  }
  const label = locale === "es-MX" ? words.translatedFromEnglish : words.translatedFromSpanish;
  return (
    <>
      <span className="block" lang={showOriginal ? undefined : locale}>
        {showOriginal ? visit.reason : visit.reasonTranslation}
      </span>
      <span className="mt-0.5 flex flex-wrap items-center gap-x-1 text-xs text-muted">
        {showOriginal ? null : <span>{label} ·</span>}
        <button
          className="underline underline-offset-2 hover:text-ink"
          onClick={() => setShowOriginal((current) => !current)}
          type="button"
        >
          {showOriginal ? words.showTranslation : words.showOriginal}
        </button>
        <TranslationNote copy={words} modelId={visit.reasonTranslationModelId} />
      </span>
    </>
  );
}
