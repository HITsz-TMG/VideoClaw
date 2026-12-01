export interface VideoCancelTicket {
  jobId: string;
  generation: number;
}

export class VideoCancelFence {
  constructor(getContext: () => { tool: string; jobId: string | null });
  begin(jobId: string): VideoCancelTicket;
  isCurrent(ticket: VideoCancelTicket): boolean;
}

export class VideoPollCoordinator {
  begin(): number | null;
  isCurrent(ticket: number): boolean;
  finish(ticket: number, terminal?: boolean): boolean;
}
