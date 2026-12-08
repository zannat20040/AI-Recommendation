export { ApiError } from "./client";
export * from "./universities";
export * from "./alumni";
export * from "./records";
export * from "./admin-management";
export * from "./auth";
export * from "./courses";
export * from "./activity";
export * from "./sidebar";
export * from "./oldData";

import { universitiesApi } from "./universities";
import { alumniApi } from "./alumni";
import { recordsApi } from "./records";
import { adminManagementApi } from "./admin-management";
import { authApi } from "./auth";
import { coursesApi } from "./courses";
import { activityApi } from "./activity";
import { sidebarApi } from "./sidebar";
import { oldDataApi } from "./oldData";

export const api = {
  ...universitiesApi,
  ...alumniApi,
  ...recordsApi,
  ...adminManagementApi,
  ...authApi,
  ...coursesApi,
  ...activityApi,
  ...sidebarApi,
  ...oldDataApi,
};
