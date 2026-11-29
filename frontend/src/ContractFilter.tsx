import type { Card } from "./api";
import { useSettings, useStored } from "./settings";

type Contract = NonNullable<Card["contract_type"]>;
export type ContractChoice = "all" | Contract;
const CHOICES: readonly ContractChoice[] = ["all", "permanent", "fixed_term", "internship", "apprenticeship"];

/** The contract type chosen on the Review and Applications screens: one choice, kept in localStorage. */
export const useContractChoice = () => useStored("applai.contract", CHOICES, "all");

/** « Tous », then one button per contract type with how many of the items have it. */
export default function ContractFilter({
  items,
  choice,
  onChoose,
}: {
  items: readonly { contract_type: Card["contract_type"] }[];
  choice: ContractChoice;
  onChoose: (choice: ContractChoice) => void;
}) {
  const { t } = useSettings();
  return (
    <div role="group" aria-label={t("review.contract.label")} className="flex flex-wrap gap-1 rounded-pill bg-surface p-1">
      {CHOICES.map((type) => (
        <button
          key={type}
          type="button"
          aria-pressed={type === choice}
          onClick={() => onChoose(type)}
          className={`min-h-11 cursor-pointer rounded-pill px-4 font-medium focus-visible:outline-2 focus-visible:outline-link ${
            type === choice ? "bg-primary text-on-primary hover:brightness-90" : "text-muted hover:text-text"
          }`}
        >
          {t("review.contract.option", {
            name: t(type === "all" ? "review.contract.all" : `contract.${type}`),
            n: items.filter((item) => type === "all" || item.contract_type === type).length,
          })}
        </button>
      ))}
    </div>
  );
}

/** Whether an item of that contract type shows under the choice. */
export const matches = (choice: ContractChoice, item: { contract_type: Card["contract_type"] }) =>
  choice === "all" || item.contract_type === choice;
