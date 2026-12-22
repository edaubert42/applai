import { api } from "../api";
import OneClickButton from "./OneClickButton";
import { type MessageKey } from "./lib/settings";

/** « Refus » on a sent application, « Annuler le refus » on a refused one: one click and no confirmation,
 * as the undo is the safety. onDone runs once the server answered, a 409 too (it had moved meanwhile).
 * label replaces « Refus » (« Confirmer » of a probable refusal). */
export default function RefusalButton({
  id,
  refused,
  onDone,
  label = "applications.refuse",
}: {
  id: number;
  refused: boolean;
  onDone: () => void;
  label?: MessageKey;
}) {
  return (
    <OneClickButton
      call={() => (refused ? api.undoRefusal(id) : api.refuse(id))}
      label={refused ? "applications.refuse_undo" : label}
      failure="applications.refuse_failed"
      onDone={onDone}
    />
  );
}
