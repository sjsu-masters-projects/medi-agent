import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PatientADRPanel } from "@/components/features/patient-adr-panel";

const mocks = vi.hoisted(() => ({ fetchADRReviewQueue: vi.fn(), fetchEvidenceGlosses: vi.fn() }));
vi.mock("@/services/clinicians", async (importOriginal) => ({
    ...(await importOriginal<typeof import("@/services/clinicians")>()),
    ...mocks,
}));

const base = {
    patientId: "patient-1",
    patientFirstName: "Maya",
    patientLastName: "Patel",
    symptom: "dizziness",
    suspectMedicationName: "lisinopril",
    naranjoScore: 3,
    causality: "Possible",
    naranjoAssessment: {},
    createdAt: "2026-10-02T09:53:00Z",
};

describe("Patient ADR tab", () => {
    beforeEach(() => mocks.fetchADRReviewQueue.mockReset());

    it("lists current and past cases for the patient, linking to the case page", async () => {
        mocks.fetchADRReviewQueue.mockResolvedValue([
            { ...base, id: "adr-1", status: "draft" },
            { ...base, id: "adr-2", status: "dismissed", symptom: "cough" },
        ]);
        render(<PatientADRPanel patientId="patient-1" />);
        expect(await screen.findByText(/cough/)).toBeInTheDocument();
        expect(mocks.fetchADRReviewQueue).toHaveBeenCalledWith({ status: "all", patientId: "patient-1" });
        const links = screen.getAllByRole("link");
        expect(links.map((link) => link.getAttribute("href"))).toEqual(["/adr-reviews/adr-1", "/adr-reviews/adr-2"]);
        expect(screen.getByText("Awaiting review")).toBeInTheDocument();
        expect(screen.getByText("Dismissed")).toBeInTheDocument();
    });

    it("shows a Spanish reaction in English with the original in the tooltip", async () => {
        mocks.fetchADRReviewQueue.mockResolvedValue([{ ...base, id: "adr-1", status: "draft", symptom: "Desde hace una semana me duelen mucho los músculos de los muslos" }]);
        mocks.fetchEvidenceGlosses.mockResolvedValue({
            glosses: [{ excerpt_id: "a", excerpt: "Desde hace una semana me duelen mucho los músculos de los muslos", gloss: "For a week my thigh muscles have hurt a lot", model_id: "m" }],
        });
        render(<PatientADRPanel patientId="patient-1" />);
        const english = await screen.findByText("For a week my thigh muscles have hurt a lot");
        expect(english.parentElement?.getAttribute("title")).toContain("Original: Desde hace una semana me duelen mucho los músculos de los muslos");
        await waitFor(() => expect(mocks.fetchEvidenceGlosses).toHaveBeenCalledWith("patient-1", ["Desde hace una semana me duelen mucho los músculos de los muslos"]));
    });

    it("says so when the patient has no cases and handles a failure", async () => {
        mocks.fetchADRReviewQueue.mockResolvedValueOnce([]);
        const view = render(<PatientADRPanel patientId="patient-1" />);
        expect(await screen.findByText("No ADR cases")).toBeInTheDocument();
        view.unmount();
        mocks.fetchADRReviewQueue.mockRejectedValueOnce(new Error("private diagnostic"));
        render(<PatientADRPanel patientId="patient-1" />);
        expect(await screen.findByText("Unable to load ADR cases")).toBeInTheDocument();
        expect(screen.queryByText("private diagnostic")).not.toBeInTheDocument();
    });
});
