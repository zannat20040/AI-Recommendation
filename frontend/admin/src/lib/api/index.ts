export { ApiError } from "./client";
export * from "./universities";
export * from "./alumni";
export * from "./records";
export * from "./admin-management";
export * from "./auth";

import { universitiesApi } from "./universities";
import { alumniApi } from "./alumni";
import { recordsApi } from "./records";
import { adminManagementApi } from "./admin-management";
import { authApi } from "./auth";

export const api = {
  ...universitiesApi,
  ...alumniApi,
  ...recordsApi,
  ...adminManagementApi,
  ...authApi,
};
