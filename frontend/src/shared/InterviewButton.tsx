import { api } from "../api";
import OneClickButton from "./OneClickButton";

/** « Entretien » on a sent application, « Annuler l'entretien » once one is recorded. */
export default function InterviewButton({ id, recorded, onDone }: { id: number; recorded: boolean; onDone: () => void }) {
  return (
    <OneClickButton
      call={() => (recorded ? api.undoInterview(id) : api.recordInterview(id))}
      label={recorded ? "applications.interview_undo" : "applications.interview"}
      failure="applications.interview_failed"
      onDone={onDone}
    />
  );
}
