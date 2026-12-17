import type { ReviewProblem } from "../api";
import { useSettings } from "../shared/lib/settings";

/** The problems « Vérifier » found in one download, beside it: a blocking one in red, the others not. */
export default function CheckProblems({ problems }: { problems: ReviewProblem[] }) {
  const { t } = useSettings();
  if (problems.length === 0) return null;
  return (
    <ul aria-label={t("generate.check_problems")} className="space-y-1 text-sm">
      {problems.map((problem) => (
        <li key={`${problem.field}:${problem.message}`} className={problem.severity === "blocking" ? "text-minus" : "text-muted"}>
          {t(problem.severity === "blocking" ? "generate.check_blocking" : "generate.check_warning", { message: problem.message })}
        </li>
      ))}
    </ul>
  );
}
