export { ApiError } from "./http";
import { fleetApi } from "./fleetApi";
import { sessionsApi } from "./sessionsApi";
import { settingsApi } from "./settingsApi";
import { workflowsApi } from "./workflowsApi";

export const api = {
  ...fleetApi,
  ...sessionsApi,
  ...workflowsApi,
  ...settingsApi,
};
