import { ApiError, api, type Round } from "../api";
import OneClickButton from "../shared/OneClickButton";

/** A round deleted elsewhere meanwhile is no failure: the board, loaded again, shows it gone. */
export const orGone = (call: Promise<void>) =>
  call.catch((error: unknown) => {
    if (!(error instanceof ApiError && error.status === 404)) throw error;
  });

const LABELS = { done: "rounds.status.done", cancelled: "rounds.status.cancelled", planned: "rounds.undo" } as const;

/** One click that says a round is done or cancelled, or undoes it (planned). onMarked: applAI recorded it,
 * which a round deleted or an application refused meanwhile (onDone alone) is not. */
export default function RoundButton({ id, round, status, onDone, onMarked }: {
  id: number; round: Round; status: Round["status"]; onDone: () => void; onMarked?: () => void;
}) {
  return (
    <OneClickButton
      call={() => orGone(api.changeRound(id, round.id, { status }).then(onMarked))}
      label={LABELS[status]} failure="rounds.failed" onDone={onDone}
    />
  );
}
