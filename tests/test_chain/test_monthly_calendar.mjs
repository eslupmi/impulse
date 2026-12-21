import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

let moduleSource = await readFile(new URL('../../static/js/chains.js', import.meta.url), 'utf8');
// Skip the leading semicolon-terminated imports; their UI dependencies aren't used here.
moduleSource = moduleSource.trimStart();
while (moduleSource.startsWith('import ')) {
    const end = moduleSource.indexOf(';');
    assert.notEqual(end, -1, 'Expected a semicolon after the import');
    moduleSource = moduleSource.slice(end + 1).trimStart();
}
moduleSource += '\nexport {expandRecurringEvents};';
const {expandRecurringEvents} = await import(
    `data:text/javascript;base64,${Buffer.from(moduleSource).toString('base64')}`
);

function date(day, hour = 10) {
    return new Date(`${day}T${String(hour).padStart(2, '0')}:00:00`);
}

function expand(start, through, repeatEnd = null) {
    return expandRecurringEvents([{
        id: 'shift', start: date(start).toISOString(), end: date(start, 11).toISOString(),
        repeat: 'monthly', repeatEnd: repeatEnd?.toISOString(),
    }], date(start, 0), date(through, 23));
}

for (const [start, ...expected] of [
    ['2027-01-31', '2027-02-28', '2027-03-31', '2027-04-30'],
    ['2028-01-31', '2028-02-29', '2028-03-31', '2028-04-30'],
    ['2026-12-31', '2027-01-31', '2027-02-28', '2027-03-31'],
    ['2027-07-31', '2027-08-31', '2027-09-30', '2027-10-31'],
    ['2027-03-31', '2027-04-30', '2027-05-31', '2027-06-30'],
]) {
    test(`monthly calendar clamps ${start} to each month without drifting`, () => {
        const occurrences = expand(start, expected.at(-1)).filter(event => event.isOccurrence);
        assert.deepEqual(occurrences.map(event => event.start), expected.map(day => date(day).toISOString()));
        assert.deepEqual(occurrences.map(event => event.end), expected.map(day => date(day, 11).toISOString()));
        assert.equal(new Set(occurrences.map(event => event.id)).size, expected.length);
    });
}

test('monthly calendar includes an occurrence ending exactly at the repeat cutoff', () => {
    const occurrences = expand('2027-01-31', '2027-04-30', date('2027-02-28', 11))
        .filter(event => event.isOccurrence);
    assert.deepEqual(occurrences.map(event => event.start), [date('2027-02-28').toISOString()]);
    assert.equal(occurrences[0].isLastOccurrence, true);
});
