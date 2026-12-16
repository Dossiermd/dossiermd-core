import { apiReferenceUrl } from "../lib/apiReference";

export interface ApiReferenceOptions {
  backendBase?: string;
  developmentDocs?: boolean;
}

export function ApiReferenceLink({ backendBase, developmentDocs }: ApiReferenceOptions) {
  return <a className="font-medium text-primary underline" href={apiReferenceUrl(backendBase, developmentDocs)} target="_blank" rel="noreferrer">API reference</a>;
}
