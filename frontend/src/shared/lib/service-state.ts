import { CATEGORIES, type Service, type ServiceState, type Services } from "../../api";

/** The color of a service's dot, by state. */
export const STATE_DOT: Record<ServiceState, string> = {
  red: "bg-minus",
  orange: "bg-unknown",
  green: "bg-plus",
};

/** The worst state of all services, and the services in it: red before orange before green. */
export function worstState(services: Services): { state: ServiceState; at_fault: Service[] } {
  const all = CATEGORIES.flatMap((category) => services[category]);
  for (const state of ["red", "orange"] as const) {
    const at_fault = all.filter((service) => service.state === state);
    if (at_fault.length) return { state, at_fault };
  }
  return { state: "green", at_fault: [] };
}

/** "claude-haiku-5-5" as "Haiku 5.5"; a name of another shape stays as it is. */
export function modelName(model: string): string {
  return model.replace(
    /^claude-([a-z])([a-z]+)-(\d+)-(\d+)$/,
    (_, first: string, rest: string, major: string, minor: string) => `${first.toUpperCase()}${rest} ${major}.${minor}`,
  );
}

/** What to do about a service not green: its hint code in the candidate's language; a hint that is no code (a settings file's own error) as the API sent it. */
export function serviceHint(service: Service, lookup: (key: string) => string | undefined): string | null {
  if (service.state === "green" || !service.hint) return null;
  return lookup(`settings.hint.${service.hint}`) ?? service.hint;
}

/** A service's name in the candidate's language; one the translation files do not name (a new source) shows its id. */
export function serviceName(id: string, lookup: (key: string) => string | undefined): string {
  return lookup(`settings.service.${id}`) ?? id;
}
