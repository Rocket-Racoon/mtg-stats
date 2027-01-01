import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  CLIENT_MESSAGE_TYPES,
  SERVER_MESSAGE_TYPES,
  SOCKET_CLOSE_CODES,
  SOCKET_ERROR_CODES,
} from './index';

const contract = readFileSync(new URL('../CONTRACT.md', import.meta.url), 'utf8');

/** First cell of each table row under the heading, taken from `code` spans. */
function firstCells(heading: string): string[] {
  const start = contract.indexOf(`\n${heading}\n`);
  if (start < 0) throw new Error(`CONTRACT.md has no heading ${heading}`);
  const rest = contract.slice(start + heading.length + 2);
  const end = rest.search(/\n#{1,3} /);
  const section = end < 0 ? rest : rest.slice(0, end);
  return [...section.matchAll(/^\| `?([a-z_0-9]+)`? *\|/gm)].map((m) => m[1]!);
}

describe('CONTRACT.md section 9 stays in sync with the socket message types', () => {
  it('lists the client messages', () => {
    expect(firstCells('### 9.2 Client to server')).toEqual(['type', ...CLIENT_MESSAGE_TYPES]);
  });

  it('lists the server messages', () => {
    expect(firstCells('### 9.3 Server to client')).toEqual(['type', ...SERVER_MESSAGE_TYPES]);
  });

  it('lists the error codes', () => {
    expect(firstCells('### 9.4 Error codes')).toEqual(['code', ...SOCKET_ERROR_CODES]);
  });

  it('lists the close codes', () => {
    expect(firstCells('### 9.5 Close codes')).toEqual([
      'code',
      ...Object.values(SOCKET_CLOSE_CODES).map(String),
    ]);
  });
});
