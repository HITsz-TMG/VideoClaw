import test from 'node:test';
import assert from 'node:assert/strict';

import { resolveMergedSelection } from '../lib/assetSelection.mjs';

test('a newly generated path becomes the selected image', () => {
  assert.equal(
    resolveMergedSelection({
      existingSelected: '/old.png',
      existingVersions: ['/old.png'],
      incomingSelected: '/new.png',
    }),
    '/new.png',
  );
});

test('an existing user selection is preserved when no new version arrives', () => {
  assert.equal(
    resolveMergedSelection({
      existingSelected: '/old.png',
      existingVersions: ['/old.png', '/older.png'],
      incomingSelected: '/older.png',
    }),
    '/old.png',
  );
});

test('backend selection is used when the user has not chosen a version', () => {
  assert.equal(
    resolveMergedSelection({
      existingSelected: '',
      existingVersions: [],
      incomingSelected: '/first.png',
    }),
    '/first.png',
  );
});

test('missing incoming selection keeps the current selection', () => {
  assert.equal(
    resolveMergedSelection({
      existingSelected: '/old.png',
      existingVersions: ['/old.png'],
      incomingSelected: '',
    }),
    '/old.png',
  );
});
