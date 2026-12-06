import * as api from '../../api/client.js';
import * as workflow from '../../api/platform.js';

export function createCollaborationService(client = api, workflowApi = workflow) {
  return {
    getCapabilities: (...args) => client.getCollaborationCapabilities(...args),
    getTemplates: (...args) => client.getCollaborationTemplates(...args),
    list: (...args) => client.listCollaborationWorkflows(...args),
    detail: (...args) => client.getCollaborationWorkflow(...args),
    create: (...args) => client.createCollaborationWorkflow(...args),
    lookup: (...args) => client.lookupCollaborationOperation(...args),
    events: (...args) => workflowApi.getWorkflowEvents(...args),
    control: (...args) => workflowApi.controlWorkflow(...args),
    stepControl: (...args) => workflowApi.controlWorkflowStep(...args),
    acceptance: (...args) => workflowApi.acceptWorkflow(...args),
    artifactUrl: (...args) => workflowApi.getPlatformArtifactContentUrl(...args),
  };
}
