/** The scan and the refusals read in the mailbox, as src/applai/api/watch.py serves them. */

import { request, requestEmpty } from "./client";

/** A refusal read in a mail that the candidate has not marked seen; on a sent application, a probable one. */
export interface UnseenRefusal {
  id: number;
  company: string;
  title: string;
  state: "sent" | "refused";
  refusal_received_at: string | null;
  quote: string;
  /** The company's logo file, as on its review card. */
  logo: string | null;
}

export interface ScanStatus {
  running: boolean;
  stopping: boolean;
  active_service: string | null;
  services_used: string[];
  last_scan: {
    started_at: string;
    finished_at: string | null;
    by_hand: boolean;
    new_offers: number;
    errors: string[];
  } | null;
  next_slot: string | null;
  manual_scan_in_s: number | null;
  linkedin_reads_today: number;
  linkedin_reads_per_day: number;
  /** The LinkedIn offers the running scan went through, out of the new ones; null when no scan reads LinkedIn. */
  linkedin_progress: { read: number; total: number } | null;
  /** The offers created in the last 24 hours, by source; the ones added by hand under "manual". */
  last_24h: Record<string, number>;
}

export const watchApi = {
  /** « Vu »: the refusal read in the mail received at that date (409 if it is no longer the stored one). */
  refusalSeen: (id: number, received_at: string) => requestEmpty("POST", `/api/applications/${id}/refusal/seen`, { received_at }),
  unseenRefusals: () => request<UnseenRefusal[]>("GET", "/api/refusals/unseen"),
  scanStatus: () => request<ScanStatus>("GET", "/api/scan"),
  startScan: () => request<unknown>("POST", "/api/scan"),
  stopScan: () => requestEmpty("POST", "/api/scan/stop"),
  endLinkedInStop: (stop: number) => requestEmpty("POST", `/api/linkedin/stops/${stop}/resume`),
  stopAlert: (source: string, last_alert_at: string) => requestEmpty("POST", `/api/alerts/${source}/stop`, { last_alert_at }),
};
