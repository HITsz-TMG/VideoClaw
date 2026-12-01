export class VideoCancelFence {
  constructor(getContext) {
    this.getContext = getContext;
    this.generation = 0;
  }

  begin(jobId) {
    const generation = ++this.generation;
    return { jobId, generation };
  }

  isCurrent(ticket) {
    if (!ticket || ticket.generation !== this.generation) return false;
    const context = this.getContext();
    return context.tool === 'video' && context.jobId === ticket.jobId;
  }
}

export class VideoPollCoordinator {
  constructor() {
    this.inFlight = false;
    this.sequence = 0;
    this.stopped = false;
  }

  begin() {
    if (this.inFlight || this.stopped) return null;
    this.inFlight = true;
    this.sequence += 1;
    return this.sequence;
  }

  isCurrent(ticket) {
    return ticket === this.sequence;
  }

  finish(ticket, terminal = false) {
    if (ticket !== this.sequence) return false;
    this.inFlight = false;
    if (terminal) this.stopped = true;
    return true;
  }
}
