import { useEffect, useRef, useState } from "react";
import type { Card } from "../api";
import { useSettings, useStored } from "./lib/settings";

type Contract = NonNullable<Card["contract_type"]>;
export type ContractChoice = "all" | Contract;
const CHOICES: readonly ContractChoice[] = ["all", "permanent", "fixed_term", "internship", "apprenticeship"];

/** The contract type chosen on the Review and Applications screens: one choice, kept in localStorage. */
export const useContractChoice = () => useStored("applai.contract", CHOICES, "all");

/**
 * A short visible label and a menu button, as « Contrat  Tous (62) »: a click opens the choices below it, a choice, a
 * click outside or Escape closes them. name is the button's accessible name, followed by the current choice.
 */
export function Picker<T extends string>({
  label,
  name,
  value,
  options,
  onChoose,
}: {
  label: string;
  name: string;
  value: T;
  options: readonly { value: T; text: string }[];
  onChoose: (value: T) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => box.current?.contains(event.target as Node) || setOpen(false);
    const escape = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);
  const current = options.find((option) => option.value === value) ?? options[0]!;
  return (
    <div ref={box} className="relative flex items-center gap-2 text-sm text-muted">
      {label}
      <button
        type="button"
        aria-label={`${name} (${current.text})`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-pill border border-border bg-surface pr-3 pl-4 font-semibold text-text hover:border-link focus-visible:outline-2 focus-visible:outline-link"
      >
        {current.text}
        <svg aria-hidden="true" viewBox="0 0 16 16" className={`size-4 text-muted transition-transform ${open ? "rotate-180" : ""}`}>
          <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {open && (
        <div role="menu" aria-label={name} className="absolute top-full right-0 z-10 mt-2 min-w-48 rounded-block border border-border bg-surface p-1.5 shadow-lg">
          {options.map((option) => (
            <button
              key={option.value}
              type="button"
              role="menuitemradio"
              aria-checked={option.value === value}
              onClick={() => {
                onChoose(option.value);
                setOpen(false);
              }}
              className={`flex min-h-10 w-full cursor-pointer items-center justify-between gap-4 rounded-xl px-3 text-left whitespace-nowrap hover:bg-raised focus-visible:outline-2 focus-visible:outline-link ${option.value === value ? "font-semibold text-link" : "text-text"}`}
            >
              {option.text}
              {option.value === value && (
                <svg aria-hidden="true" viewBox="0 0 16 16" className="size-4">
                  <path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** A menu of the contract types: « Tous », then each type with how many of the items have it. */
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
    <Picker
      label={t("review.contract.short")}
      name={t("review.contract.label")}
      value={choice}
      onChoose={onChoose}
      options={CHOICES.map((type) => ({
        value: type,
        text: t("review.contract.option", {
          name: t(type === "all" ? "review.contract.all" : `contract.${type}`),
          n: items.filter((item) => type === "all" || item.contract_type === type).length,
        }),
      }))}
    />
  );
}

/** Whether an item of that contract type shows under the choice. */
export const matches = (choice: ContractChoice, item: { contract_type: Card["contract_type"] }) =>
  choice === "all" || item.contract_type === choice;
