export interface QuarantineSlotLike {
  resource_key?: string;
  attempt_id?: string | null;
  submission_state?: string | null;
}

export interface QuarantineReleaseRequest {
  resource_key: string;
  reason: string;
  expected_attempt_id: string | null;
  expected_remote_job_id: null;
  expected_submission_state: string | null;
  force: boolean;
}

export function buildQuarantineReleaseRequest(
  item: QuarantineSlotLike,
): QuarantineReleaseRequest | null;
