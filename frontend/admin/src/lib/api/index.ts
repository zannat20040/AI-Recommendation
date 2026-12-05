export { ApiError } from "./client";
export * from "./universities";
export * from "./alumni";
export * from "./records";
export * from "./admin-management";
export * from "./auth";
export * from "./courseEntries";
export * from "./courseEntryImport";
export * from "./courses";
export * from "./activity";

import { universitiesApi } from "./universities";
import { alumniApi } from "./alumni";
import { recordsApi } from "./records";
import { adminManagementApi } from "./admin-management";
import { authApi } from "./auth";
import { courseEntriesApi } from "./courseEntries";
import { courseEntryImportApi } from "./courseEntryImport";
import { coursesApi } from "./courses";
import { activityApi } from "./activity";

export const api = {
  ...universitiesApi,
  ...alumniApi,
  ...recordsApi,
  ...adminManagementApi,
  ...authApi,
  ...courseEntriesApi,
  ...courseEntryImportApi,
  ...coursesApi,
  ...activityApi,
};
