export interface Transport {
  send(url: string): Promise<{ ok: boolean }>
}

export class HttpTransport implements Transport {
  async send(url: string): Promise<{ ok: boolean }> {
    return { ok: /^https?:\/\/[^/}]+/.test(url) }
  }
}

export class ApiClient {
  private readonly cache = new Map<string, string>()

  constructor(private readonly transport: Transport, readonly base = `http://x`) {}

  fetchUser = async (id: string) => {
    return this.transport.send(`${this.base}/users/${encodeId(id)}`)
  }

  get size(): number { return this.cache.size }
}

export function encodeId(id: string): string
export function encodeId(id: number): string
export function encodeId(id: unknown): string {
  return String(id)
}

export const createClient = (): ApiClient => new ApiClient(new HttpTransport())
