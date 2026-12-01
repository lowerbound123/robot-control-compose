export type ServerConfig = {
  llm: boolean; endpoint: string; model: string; api_key: string; timeout_s: number;
  live_key: string; enabled: boolean; host: string; tls_name: string; effort: string | null;
}
declare const configuration: {
  parseConfig(value: unknown, openaiKey?: string): ServerConfig;
  publicConfig(config: ServerConfig): { live?: boolean; llm: boolean; enabled: boolean; model: string; timeout_s: number; effort: string | null };
  nginxLocation(config: ServerConfig): string;
  rcUpstream(value?: string, hosts?: string): string;
}
export default configuration
