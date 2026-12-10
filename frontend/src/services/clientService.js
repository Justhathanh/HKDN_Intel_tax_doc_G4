import { apiRequest } from "./api";

export function listClients() {
  return apiRequest("/clients");
}

export function createBatch({ client_id, engagement_id, entity_id }) {
  return apiRequest("/batches", {
    method: "POST",
    body: JSON.stringify({
      client_id,
      engagement_id,
      ...(entity_id ? { entity_id } : {}),
    }),
  });
}
