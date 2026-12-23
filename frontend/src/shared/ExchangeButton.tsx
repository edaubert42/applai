import { api } from "../api";
import OneClickButton from "./OneClickButton";

/** « Échange » on a sent application, for a call or a message applAI cannot read, « Annuler l'échange » once
 * one is recorded. */
export default function ExchangeButton({ id, recorded, onDone }: { id: number; recorded: boolean; onDone: () => void }) {
  return (
    <OneClickButton
      call={() => (recorded ? api.undoExchange(id) : api.recordExchange(id))}
      label={recorded ? "applications.exchange_undo" : "applications.exchange"}
      failure={recorded ? "applications.exchange_undo_failed" : "applications.exchange_failed"}
      onDone={onDone}
    />
  );
}
