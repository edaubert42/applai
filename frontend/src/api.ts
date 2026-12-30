/** The API's JSON, as src/applai/api/ serves it: the screens import the types and `api` from here. */

import { applicationsApi } from "./api/applications";
import { applyApi } from "./api/apply";
import { controlApi } from "./api/control";
import { formApi } from "./api/form";
import { offersApi } from "./api/offers";
import { textsApi } from "./api/texts";
import { trainingApi } from "./api/training";
import { watchApi } from "./api/watch";

export { ApiError } from "./api/client";
export * from "./api/applications";
export * from "./api/apply";
export * from "./api/control";
export * from "./api/form";
export * from "./api/offers";
export * from "./api/texts";
export * from "./api/training";
export * from "./api/watch";

export const api = {
  ...offersApi,
  ...applicationsApi,
  ...applyApi,
  ...formApi,
  ...textsApi,
  ...trainingApi,
  ...controlApi,
  ...watchApi,
};
