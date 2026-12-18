// The account shape Files' data views read their subtitle from.

export interface ConnectedAccount {
  key: string;
  scope: string;
  service: string;
  account: string | null;
  access: string;
  permissions: string[];
  data_type: string | null;
}
