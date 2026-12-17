export type Mode = 'api' | 'demo';
export type View = 'chat' | 'history' | 'monitors';
export type Phase = 'idle' | 'awaiting_clarification' | 'awaiting_xhs_consent' |
  'awaiting_xhs_login_consent' | 'awaiting_platform_confirmation' |
  'awaiting_commerce_confirmation' | 'awaiting_jd_access_consent';
export interface Candidate {
  id: string;
  title: string;
  url?: string;
  priceCents?: number;
  originalPriceCents?: number;
  shippingCostCents?: number;
  shippingCurrency?: string;
  currency?: string;
  condition?: string;
  observedAt?: string;
  source?: string;
  imageUrl?: string;
  shopName?: string;
  priceScope?: string;
}
export interface ResearchModel {
  model: string;
  fitReason?: string;
  pros: string[];
  cons: string[];
  urls: string[];
}
export interface Reply {
  sessionId: string;
  turnId: number;
  answer: string;
  verified: boolean | null;
  phase: Phase;
  candidates: Candidate[];
  models: ResearchModel[];
  platform?: string;
  features: string[];
  issues: string[];
  sources: string[];
  errors: string[];
  proposedPlatform?: string;
}
export interface ChatJob {
  id: string; sessionId: string; status: 'queued' | 'running' | 'complete' | 'failed'; stage: string;
  result?: Reply; errorCode?: string;
}
export interface Turn {
  id: string;
  turnId?: number;
  requestId?: string;
  requestSessionId?: string;
  jobId?: string;
  stage?: string;
  user: string;
  answer?: string;
  reply?: Reply;
  createdAt: string;
  status: 'pending' | 'complete' | 'error' | 'interrupted';
  error?: string;
}
export interface Conversation {
  userId?: string;
  id: string;
  mode: Mode;
  dataSource?: string;
  sessionId?: string;
  title: string;
  createdAt: string;
  updatedAt: string;
  turns: Turn[];
  phase: Phase;
  expired?: boolean;
}
export interface Readiness {
  userId: string;
  status: string;
  dataSource: string;
}
export interface Snapshot {
  sessionId: string;
  phase: Phase;
  candidates: Candidate[];
  models: ResearchModel[];
  platform?: string;
  proposedPlatform?: string;
  turns: { turnId: number; user: string; assistant: string; createdAt: string }[];
}
export interface Monitor {
  platform?: string;
  marketplaceId?: string;
  priceScope?: string;
  id: string;
  skuId: string;
  title: string;
  status: string;
  currentPriceCents?: number;
  targetPriceCents?: number;
  currency?: string;
  lastCheckedAt?: string;
  lastError?: string;
}
export interface PriceHistory {
  currency?: string;
  skuId: string;
  points: { date: string; priceCents: number; sources: string[] }[];
  quality: string;
}
