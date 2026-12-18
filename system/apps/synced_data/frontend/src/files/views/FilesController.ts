// The few things Files' data views ask of the Files window, as the Synced data page gives them.

import type { ConnectedAccount } from "../models/accounts";
import type { EmailView } from "../models/email";
import type { DataLayout } from "../models/preferences";
import type { StravaView } from "../models/strava";

export interface FilesController {
  email: EmailView;
  strava: StravaView;
  hasRoomForColumns: boolean;
  dataLayoutOf(page: string): DataLayout;
  setDataLayout(page: string, layout: DataLayout): void;
  sync: { isSyncingApp(type: string): boolean; start(type: string | null): Promise<void> | void };
  model: { accounts: ConnectedAccount[] | null };
}
