import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

let moduleSource = await readFile(new URL('../../static/js/chains.js', import.meta.url), 'utf8');
// Skip UI imports and stub the shared options that require a browser DOM.
moduleSource = moduleSource.trimStart();
while (moduleSource.startsWith('import ')) {
    const end = moduleSource.indexOf(';');
    assert.notEqual(end, -1, 'Expected a semicolon after the import');
    moduleSource = moduleSource.slice(end + 1).trimStart();
}
moduleSource += `
const getSharedCalendarOptions = () => ({});
export {expandRecurringEvents, buildMainCalendarOptions, buildMonthCalendarOptions, countOverlappingEvents, applyServerChains};
`;
const {
    expandRecurringEvents, buildMainCalendarOptions, buildMonthCalendarOptions, countOverlappingEvents, applyServerChains,
} = await import(
    `data:text/javascript;base64,${Buffer.from(moduleSource).toString('base64')}`
);

function date(day, hour = 10) {
    return new Date(`${day}T${String(hour).padStart(2, '0')}:00:00`);
}

function shift(repeat, day = '2027-01-03', until = null) {
    return {
        id: 'shift', start: date(day).toISOString(), end: date(day, 11).toISOString(),
        repeat, repeatEnd: until?.toISOString(),
    };
}

function expand(start, through, repeatEnd = null) {
    return expandRecurringEvents([shift('monthly', start, repeatEnd)], date(start, 0), date(through, 23));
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

test('daily shifts continue beyond 52 repeats', () => {
    const daily = shift('daily', '2027-01-01');
    const events = expandRecurringEvents([daily], date('2027-01-01', 0), date('2027-03-02', 0));
    assert.equal(events.length, 60);
    assert.equal(events.at(-1).start, date('2027-03-01').toISOString());
});

test('a daily shift without an explicit end can overlap a distant range', () => {
    const daily = {id: 'shift', repeat: 'daily', start: '2000-01-01T10:00:00Z'};
    const from = new Date('2050-01-01T00:00:00Z');
    const until = new Date('2050-01-02T00:00:00Z');
    const events = expandRecurringEvents([daily], from, until);
    assert.deepEqual(events.map(event => event.start), ['2049-12-31T10:00:00.000Z', '2050-01-01T10:00:00.000Z']);
});

test('the first yearly repeat stays on March 1 across a leap day', () => {
    const yearly = shift('yearly', '2023-03-01');
    const events = expandRecurringEvents([yearly], date('2023-03-01'), date('2024-03-02'));
    assert.equal(events[1].start, date('2024-03-01').toISOString());
});

test('yearly shifts restore leap day after clamping and stay anchored across leap years', () => {
    const yearly = shift('yearly', '2024-02-29');
    const events = expandRecurringEvents([yearly], date('2025-01-01'), date('2029-03-01'));
    assert.deepEqual(events.map(event => event.start),
        ['2025-02-28', '2026-02-28', '2027-02-28', '2028-02-29', '2029-02-28']
            .map(day => date(day).toISOString()));
});

test('a Sunday to Tuesday repeat overlaps the next week, excluding touching boundaries', () => {
    const weekly = {...shift('weekly'), end: date('2027-01-05').toISOString()};
    const events = expandRecurringEvents([weekly], date('2027-01-11', 0), date('2027-01-17'));
    assert.deepEqual(events.map(event => event.start), [date('2027-01-10').toISOString()]);
    assert.equal(events[0].end, date('2027-01-12').toISOString());
    assert.deepEqual(expandRecurringEvents([weekly], date('2027-01-12'), date('2027-01-17')), []);
});

test('the last visible repeat is not the last in the series when the next fits exactly', () => {
    const weekly = shift('weekly', '2027-01-03', date('2027-01-17', 11));
    const [visible] = expandRecurringEvents([weekly], date('2027-01-10'), date('2027-01-11'));
    assert.equal(visible.originalId, weekly.id);
    assert.ok(!visible.isLastOccurrence);
    const [last] = expandRecurringEvents([weekly], date('2027-01-17'), date('2027-02-01'));
    assert.equal(last.isLastOccurrence, true);
});

test('a cutoff inside the next shift excludes it and marks the preceding shift as last', () => {
    const until = date('2027-01-17');
    until.setMinutes(30);
    const weekly = shift('weekly', '2027-01-03', until);
    const events = expandRecurringEvents([weekly], date('2027-01-10'), date('2027-01-18'));
    assert.deepEqual(events.map(event => event.start), [date('2027-01-10').toISOString()]);
    assert.equal(events[0].isLastOccurrence, true);
});

test('the original is last when the cutoff falls before the first repeat', () => {
    const weekly = shift('weekly', '2027-01-03', date('2027-01-08'));
    const [original] = expandRecurringEvents([weekly], date('2027-01-03'), date('2027-01-04'));
    assert.equal(original.id, weekly.id);
    assert.equal(original.isOriginal, true);
    assert.equal(original.isLastOccurrence, true);
});

test('week and month request their own ranges from the current chain snapshot', () => {
    const week = buildMainCalendarOptions().events;
    const month = buildMonthCalendarOptions().events;
    applyServerChains([shift('monthly', '2026-12-31')]);
    const weekRange = {start: date('2052-02-26'), end: date('2052-03-04')};
    const monthRange = {start: date('2052-03-01'), end: date('2052-04-01')};
    function fetchEvents(source, range) {
        let events;
        source(range, result => { events = result; });
        return events;
    }
    const [leapDay] = fetchEvents(week, weekRange);
    assert.equal(leapDay.start, date('2052-02-29').toISOString());
    assert.equal(leapDay.editable, false);
    assert.equal(leapDay.extendedProps.originalId, 'shift');
    assert.deepEqual(fetchEvents(month, monthRange).map(event => event.start), [date('2052-03-31').toISOString()]);
    applyServerChains([]);
    assert.deepEqual(fetchEvents(week, weekRange), []);
    assert.deepEqual(fetchEvents(month, monthRange), []);
});

test('drag overlap checks include originals beyond the loaded view and exclude the dragged shift', () => {
    const first = shift('weekly');
    const second = {...shift(null), id: 'other'};
    applyServerChains([first, second]);
    assert.equal(countOverlappingEvents(date('2027-01-03'), date('2027-01-03', 12)), 2);
    assert.equal(countOverlappingEvents(date('2027-01-03'), date('2027-01-03', 12), first.id), 1);
});
