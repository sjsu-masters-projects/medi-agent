import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { IntakeAnswerForm } from "@/components/features/intake-answer-form";
import type { IntakeQuestion } from "@/types";

const question: IntakeQuestion = { id: "product", answer_type: "product", wording: { "en-US": "Product question", "es-MX": "Pregunta del producto" } };

const copyConcern = { "en-US": "I am concerned about a medicine or other product", "es-MX": "Me preocupa algún medicamento u otro producto" };

it.each([
    ["en-US", "Choose an option", "Save answer"],
    ["es-MX", "Elige una opción", "Guardar respuesta"],
] as const)("starts the product choice on a hidden placeholder that cannot be submitted (%s)", (locale, placeholder, save) => {
    const onSave = vi.fn();
    render(<IntakeAnswerForm question={question} locale={locale} disabled={false} save={onSave} />);
    const select = screen.getByLabelText(question.wording[locale]) as HTMLSelectElement;
    const option = select.options[0];
    expect(option.textContent).toBe(placeholder);
    expect(option.value).toBe("");
    expect(option.disabled).toBe(true);
    expect(option.hidden).toBe(true);
    expect(select.value).toBe("");
    expect(Array.from(select.options).map((o) => o.textContent)).not.toContain(copyConcern[locale]);
    fireEvent.click(screen.getByRole("button", { name: save }));
    expect(onSave).not.toHaveBeenCalled();
});
