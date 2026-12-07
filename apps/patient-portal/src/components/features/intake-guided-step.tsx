"use client";

import { useEffect, useRef, useState } from "react";
import { getSymptomIntakeCopy } from "@/content/symptom-intake-copy";
import { Button } from "@/components/ui/button";
import type { IntakeBatchItem, IntakeQuestion, Locale, SymptomIntake } from "@/types";

/** Approved questions grouped in release order; each group is submitted as one batch. */
const STEPS = [
    ["description", "location", "onset", "duration", "course"],
    ["severity", "associated", "red_flags"],
    ["product", "concomitant", "history", "outcome"],
];
const ANSWER_TYPES: Record<string, IntakeQuestion["answer_type"]> = { severity: "rating", product: "product" };

/** The step holding the current question, or null when the draft keeps the one-question flow. */
export function guidedStep(draft: SymptomIntake): number | null {
    const current = draft.current_question;
    if (!draft.medications || !current) return null;
    const index = STEPS.findIndex((ids) => ids.includes(current.id));
    if (index < 0) return null;
    const fits = STEPS[index].every((id) => draft.questions?.some((q) => q.id === id && q.answer_type === (ANSWER_TYPES[id] ?? "text")));
    return fits ? index : null;
}

type Choice = "unknown" | "declined";
function without<T>(record: Record<string, T>, id: string): Record<string, T> {
    return Object.fromEntries(Object.entries(record).filter(([key]) => key !== id));
}
const input = "w-full rounded-xl border border-line-strong bg-surface px-3 py-2 text-sm text-ink focus:ring-2 focus:ring-brand";
const chip = "ma-press min-h-11 rounded-full border px-3 py-1.5 text-xs font-medium";
const focusRing = "has-[:focus-visible]:ring-4 has-[:focus-visible]:ring-brand/25";
const productFields = ["name", "strength", "dose", "route", "indication", "start", "stop", "change"] as const;

export function IntakeGuidedStep({ draft, step, locale, disabled, onSubmit }: {
    draft: SymptomIntake; step: number; locale: Locale; disabled: boolean; onSubmit: (items: IntakeBatchItem[]) => void;
}) {
    const copy = getSymptomIntakeCopy(locale);
    const medications = draft.medications ?? [];
    const questions = STEPS[step].flatMap((id) => draft.answers[id] ? [] : draft.questions?.filter((q) => q.id === id) ?? []);
    const suggestion = (id: string) => typeof draft.suggestions?.[id] === "string" ? String(draft.suggestions[id]) : undefined;
    const [text, setText] = useState<Record<string, string>>(() => Object.fromEntries(STEPS[step].flatMap((id) => {
        const value = suggestion(id);
        return value === undefined ? [] : [[id, value]];
    })));
    const [choices, setChoices] = useState<Record<string, Choice>>({});
    const [product, setProduct] = useState<{ pick?: string; fields: Record<string, string> }>({ fields: {} });
    const [concomitant, setConcomitant] = useState<{ ids: string[]; none: boolean }>({ ids: [], none: false });
    const [missing, setMissing] = useState<string[]>([]);
    const form = useRef<HTMLFormElement>(null);
    useEffect(() => {
        if (document.activeElement === document.body || form.current?.contains(document.activeElement)) {
            form.current?.querySelector<HTMLElement>("textarea, input")?.focus();
        }
    }, []);

    /** Typing, picking or ticking clears a chip; a chip clears what was entered for that question. */
    function answer(id: string) {
        setChoices((all) => without(all, id));
        setMissing((ids) => ids.filter((item) => item !== id));
    }
    function choose(id: string, choice: Choice) {
        const next = choices[id] === choice ? undefined : choice;
        setChoices((all) => next ? { ...all, [id]: next } : without(all, id));
        setMissing((ids) => ids.filter((item) => item !== id));
        if (!next) return;
        setText((all) => without(all, id));
        if (id === "product") setProduct({ fields: {} });
        if (id === "concomitant") setConcomitant({ ids: [], none: false });
    }

    function item(id: string): IntakeBatchItem | null {
        const typed = (text[id] ?? "").trim();
        if (id === "severity") return typed ? { question_id: id, state: "answered", value: Number(typed), wording: typed, input_mode: "form" } : null;
        if (id === "product") {
            if (product.pick === "none") return { question_id: id, state: "answered", value: { concern: false }, wording: "", input_mode: "form" };
            if (product.pick === "other") {
                const fields = Object.fromEntries(Object.entries(product.fields).map(([key, value]) => [key, value.trim()]).filter(([, value]) => value));
                return fields.name ? { question_id: id, state: "answered", value: { ...fields, concern: true }, wording: "", input_mode: "form" } : null;
            }
            return product.pick ? { question_id: id, state: "answered", input_mode: "form", origin: { kind: "record", medication_ids: [product.pick] } } : null;
        }
        if (id === "concomitant" && concomitant.ids.length) return { question_id: id, state: "answered", input_mode: "form",
            origin: { kind: "record", medication_ids: concomitant.ids, ...(typed ? { addition: typed } : {}) } };
        if (id === "concomitant" && !typed && concomitant.none) return { question_id: id, state: "answered", value: copy.noneOnList, wording: copy.noneOnList, input_mode: "form" };
        if (!typed) return null;
        return { question_id: id, state: "answered", value: typed, wording: typed, input_mode: "form", ...(typed === suggestion(id) ? { origin: { kind: "suggestion" as const } } : {}) };
    }

    function submit() {
        const items: IntakeBatchItem[] = [];
        const blank: string[] = [];
        for (const { id } of questions) {
            const choice = choices[id];
            const next = choice ? { question_id: id, state: choice } : item(id);
            if (next) items.push(next); else blank.push(id);
        }
        setMissing(blank);
        if (blank.length) {
            form.current?.querySelector<HTMLElement>(`[data-question="${blank[0]}"] textarea, [data-question="${blank[0]}"] input`)?.focus();
            return;
        }
        if (items.length) onSubmit(items);
    }

    function chips(id: string) {
        return <div className="flex flex-wrap gap-2">{(["unknown", "declined"] as const).map((choice) => <button key={choice} type="button" aria-pressed={choices[id] === choice}
            className={`${chip} ${choices[id] === choice ? "border-brand bg-brand text-white" : "border-line-strong bg-surface text-ink-2 hover:border-brand/40"}`}
            onClick={() => choose(id, choice)}>{choice === "unknown" ? copy.unknown : copy.declined}</button>)}</div>;
    }
    function notice(id: string) {
        return missing.includes(id) ? <p id={`guided-${id}-missing`} className="text-xs font-medium text-danger-ink">{copy.needAnswer}</p> : null;
    }
    function textarea(id: string, label?: string) {
        return <textarea id={`guided-${id}`} className={input} rows={2} maxLength={1000} value={text[id] ?? ""} aria-label={label}
            aria-describedby={missing.includes(id) ? `guided-${id}-missing` : undefined} aria-invalid={missing.includes(id) || undefined}
            onChange={(event) => { const value = event.target.value; setText((all) => ({ ...all, [id]: value })); answer(id); }} />;
    }
    function option(name: string, checked: boolean, onChange: () => void, label: string, detail?: string, type: "radio" | "checkbox" = "radio") {
        return <label className={`ma-press flex min-h-11 cursor-pointer items-start gap-3 rounded-2xl border px-3 py-2.5 text-sm ${focusRing} ${checked ? "border-brand bg-brand-tint" : "border-line-strong bg-surface hover:border-brand/40"}`}>
            <input type={type} name={name} checked={checked} onChange={onChange} className="mt-0.5 h-5 w-5 shrink-0 accent-[var(--color-brand)]" />
            <span className="min-w-0"><span className="block font-medium text-ink">{label}</span>
                {detail && <span className="block text-xs text-muted">{detail}</span>}</span>
        </label>;
    }

    function field(question: IntakeQuestion) {
        const id = question.id;
        const wording = question.wording[locale];
        if (id === "severity") {
            const hint = draft.suggestions?.severity;
            return <div role="radiogroup" aria-labelledby="guided-severity-label" className="space-y-2">
                <p id="guided-severity-label" className="font-medium">{wording}</p>
                {typeof hint === "number" && <p className="text-xs text-muted">{copy.severityHint(hint)}</p>}
                <div className="grid grid-cols-5 gap-2">{Array.from({ length: 10 }, (_, i) => String(i + 1)).map((rating) => {
                    const selected = text.severity === rating;
                    return <label key={rating} className={`ma-press flex min-h-11 cursor-pointer items-center justify-center rounded-2xl border font-mono text-sm font-semibold ${focusRing} ${selected ? "border-brand bg-brand text-white" : "border-line-strong bg-surface text-ink-2 hover:border-brand/40"}`}>
                        <input type="radio" name="guided-severity" className="sr-only" value={rating} checked={selected}
                            onChange={() => { setText((all) => ({ ...all, severity: rating })); answer(id); }} />{rating}</label>;
                })}</div>
                {notice(id)}{chips(id)}
            </div>;
        }
        if (id === "product") return <fieldset className="space-y-2">
            <legend className="mb-2 font-medium">{wording}</legend>
            {medications.map((med) => <div key={med.id}>{option("guided-product", product.pick === med.id, () => { setProduct({ pick: med.id, fields: {} }); answer(id); }, med.label, copy.fromList)}</div>)}
            {option("guided-product", product.pick === "other", () => { setProduct({ pick: "other", fields: {} }); answer(id); }, copy.otherProduct)}
            {product.pick === "other" && <div className="space-y-2 pl-1">{productFields.map((key) => <label key={key} className="block text-sm">
                {{ name: copy.name, strength: copy.strength, dose: copy.dose, route: copy.route, indication: copy.indication, start: copy.startDate, stop: copy.stop, change: copy.change }[key]}
                <input className={input} maxLength={300} value={product.fields[key] ?? ""} onChange={(event) => {
                    const value = event.target.value; setProduct((current) => ({ ...current, fields: { ...current.fields, [key]: value } })); answer(id);
                }} /></label>)}</div>}
            {option("guided-product", product.pick === "none", () => { setProduct({ pick: "none", fields: {} }); answer(id); }, copy.noProduct)}
            {notice(id)}{chips(id)}
        </fieldset>;
        if (id === "concomitant") return <fieldset className="space-y-2">
            <legend className="mb-2 font-medium">{wording}</legend>
            {medications.map((med) => <div key={med.id}>{option(`guided-concomitant-${med.id}`, concomitant.ids.includes(med.id), () => {
                setConcomitant((current) => ({ none: false, ids: current.ids.includes(med.id) ? current.ids.filter((item) => item !== med.id) : [...current.ids, med.id] })); answer(id);
            }, med.label, copy.fromList, "checkbox")}</div>)}
            {medications.length > 0 && option("guided-concomitant-none", concomitant.none, () => {
                setConcomitant((current) => ({ ids: [], none: !current.none })); answer(id);
            }, copy.noneOfThese, undefined, "checkbox")}
            {medications.length > 0 && <label htmlFor={`guided-${id}`} className="block pt-1 text-sm">{copy.addition}</label>}
            {textarea(id, medications.length ? undefined : wording)}
            {notice(id)}{chips(id)}
        </fieldset>;
        const fromMessage = text[id] !== undefined && text[id] === suggestion(id);
        return <div className="space-y-2">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                <label htmlFor={`guided-${id}`} className="font-medium">{wording}</label>
                {fromMessage && <span className="rounded-full bg-brand-tint px-2 py-0.5 text-xs font-medium text-brand-ink">{copy.suggestion}</span>}
            </div>
            {textarea(id)}{notice(id)}{chips(id)}
        </div>;
    }

    return <form ref={form} className="w-full max-w-[92%] space-y-5 rounded-[20px_20px_20px_6px] bg-surface p-4 shadow-[0_1px_0_rgba(16,32,43,.04)]"
        aria-labelledby="guided-step-title" onSubmit={(event) => { event.preventDefault(); submit(); }}>
        <div className="flex items-baseline justify-between gap-2">
            <h3 id="guided-step-title" className="text-base font-semibold">{copy.steps[step]}</h3>
            <span className="font-mono text-xs text-muted">{step + 1}/{STEPS.length}</span>
        </div>
        <fieldset disabled={disabled} className="space-y-5">
            {questions.map((question) => <div key={question.id} data-question={question.id}>{field(question)}</div>)}
            <Button type="submit" fullWidth disabled={disabled}>{copy.continue}</Button>
        </fieldset>
    </form>;
}
