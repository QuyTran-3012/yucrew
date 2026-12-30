import type { AssignmentsClient } from "../assignments";
import { commandApi, type Transport } from "./accounts-client";

const base = "/api/v1/assignments";
const enc = encodeURIComponent;
export function assignmentsApi(transport: Transport): AssignmentsClient {
  const { readWithEtag, post } = commandApi(transport);
  return {
    assignments: () => readWithEtag(base),
    setAssignment: ({ scope, item, etag, ...body }, key) =>
      post(`${base}/${enc(scope)}/${enc(item)}`, body, key, etag),
    setAutomaticModel: ({ cli, tier, etag, ...body }, key) =>
      post(`${base}/automatic/${enc(cli)}/${enc(tier)}`, body, key, etag),
    resetAssignments: ({ etag, ...body }, key) => post(`${base}/reset`, body, key, etag),
  };
}
