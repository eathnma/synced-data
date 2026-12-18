// The one helper of Files' models/connections.ts the ported data views use.

export class ServerError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/** The server's own words for a refusal, or `what` and the status when it gave none. */
export async function failureOf(response: Response, what: string): Promise<ServerError> {
  let detail = "";
  try {
    const body = (await response.json()) as { detail?: unknown; error?: unknown };
    detail = typeof body.detail === "string" ? body.detail : typeof body.error === "string" ? body.error : "";
  } catch {
    detail = "";
  }
  return new ServerError(detail.trim() === "" ? `${what} (${response.status})` : detail, response.status);
}
