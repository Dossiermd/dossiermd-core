/**
 * What the pairing QR code says: which console to pair with, for whom, and the one-use code.
 * The operator app reads the same text (tests/fixtures/operator_pairing_v1.json pins both).
 */
export interface PhonePairing {
  origin: string;
  email: string;
  code: string;
}

export const phonePairingValue = ({ origin, email, code }: PhonePairing): string =>
  `dossiermd-operator:pair?v=1&origin=${encodeURIComponent(origin)}&email=${encodeURIComponent(email)}&code=${encodeURIComponent(code)}`;
