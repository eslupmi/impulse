import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const source = await readFile(new URL('../../static/js/chains.js', import.meta.url), 'utf8');

function setupEditor(invalidField = null) {
    const messages = [];
    const errors = [];
    const fields = {
        'chain-start': {value: ''},
        'chain-end': {value: ''},
        'chain-repeat': {value: 'monthly'},
        'chain-until': {value: ''},
        'steps-container': {
            querySelector: () => invalidField,
            querySelectorAll: () => [{querySelector: selector => ({value: selector === '.step-type' ? 'user' : 'alice'})}],
        },
        'chain-modal': {classList: {remove() {}}},
    };
    const context = {
        document: {
            getElementById: id => fields[id],
            createElement: () => ({}),
            body: {appendChild: el => errors.push(el.textContent)},
        },
        localStorage: {getItem: () => 'on-call'},
        crypto: {randomUUID},
        effectiveTimezone: () => 'UTC',
        parseDateTime: value => value,
        readStepMetadata: () => ({}),
        showError: message => errors.push(message),
        setTimeout() {},
        WebSocket: {OPEN: 1},
        getSocket: () => ({
            readyState: 1,
            send(payload) {
                messages.push(JSON.parse(payload));
                context.handleUiChainsSaved(true);
            },
        }),
    };
    // Run each editor with its own chain cache and browser dependencies.
    runInNewContext(source.replace(/^import [^;]+;/gm, '').replace(/^export /gm, ''), context);
    return {
        messages, errors,
        async save({start, end}) {
            fields['chain-start'].value = start;
            fields['chain-end'].value = end;
            await context.saveChain();
        },
    };
}

const earlier = {start: '2027-01-27T10:00:00Z', end: '2027-01-27T11:00:00Z'};
const later = {start: '2027-01-28T05:00:00Z', end: '2027-01-28T06:00:00Z'};

for (const [first, second] of [[later, earlier], [earlier, later]]) {
    test(`saveChain saves monthly shifts starting ${first.start} then ${second.start}`, async () => {
        const {save, messages, errors} = setupEditor();
        await save(first);
        await save(second);
        assert.deepEqual(errors, []);
        assert.deepEqual(messages.map(({event, data: {start, end, repeat}}) => ({event, start, end, repeat})),
            [first, second].map(shift => ({event: 'save_ui_chains', ...shift, repeat: 'monthly'})));
    });
}

test('saveChain allows two overlapping monthly shifts but rejects a third', async () => {
    const {save, messages, errors} = setupEditor();
    await save(earlier);
    await save(earlier);
    assert.equal(messages.length, 2);
    await save(earlier);
    assert.equal(messages.length, 2);
    assert.deepEqual(errors, ['Cannot create more than two overlapping events']);
});

test('saveChain reports an invalid step field instead of saving', async () => {
    let reported = 0;
    const {save, messages} = setupEditor({reportValidity() { reported += 1; }});
    await save(earlier);
    assert.equal(reported, 1);
    assert.deepEqual(messages, []);
});
