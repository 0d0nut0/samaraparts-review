const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '../..');
const timelineSource = fs.readFileSync(path.join(root, 'app/static/chat_timeline.js'), 'utf8');

function element() {
    return {
        children: [], listeners: {}, value: '', textContent: '', style: {}, dataset: {},
        classList: {add() {}, remove() {}, toggle() {}},
        scrollHeight: 0, scrollTop: 0, clientHeight: 0,
        appendChild(row) { this.children.push(row); },
        insertBefore(row, before) {
            if (before === null) this.children.push(row);
            else this.children.splice(this.children.indexOf(before), 0, row);
        },
        addEventListener(event, fn) { this.listeners[event] = fn; },
        querySelector() { return this.button ||= element(); },
        setAttribute() {}, focus() {}, remove() {},
        get childElementCount() { return this.children.length; },
    };
}

function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise, resolve};
}
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => data});
const tick = () => new Promise(done => setImmediate(done));

function chat(kind, fetch) {
    const elements = new Map();
    const get = id => {
        if (!elements.has(id)) elements.set(id, element());
        return elements.get(id);
    };
    const document = {
        hidden: false, getElementById: get,
        createElement: element, addEventListener() {}, querySelectorAll: () => [],
        querySelector: selector => selector === '#send button' ? get('send').querySelector() : null,
    };
    const context = vm.createContext({
        document, fetch, console,
        sessionStorage: {getItem: () => null},
        location: {pathname: '/catalog', search: '', origin: 'https://shop.example'},
        setTimeout() { return 1; }, clearTimeout() {}, setInterval() {},
    });
    context.window = context;
    vm.runInContext(timelineSource, context);
    const template = fs.readFileSync(path.join(root, 'app/templates', kind === 'admin' ? 'admin_chat.html' : '_chat_widget.html'), 'utf8');
    const source = [...template.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
    vm.runInContext(source.replaceAll('{{ thread.id }}', '1'), context);
    return {
        text: get(kind === 'admin' ? 'text' : 'chat-text'),
        log: get(kind === 'admin' ? 'log' : 'chat-log'),
        error: get(kind === 'admin' ? 'err' : 'chat-error'),
        submit: () => get(kind === 'admin' ? 'send' : 'chat-form').listeners.submit({preventDefault() {}}),
    };
}

function message(id, sender, text) { return {id, sender, text, date: '', time: ''}; }
function lines(log) { return log.children.map(row => row.children[0].textContent); }

for (const kind of ['customer', 'admin']) {
    test(`${kind}: long histories drain consecutive pages using the displayed cursor`, {timeout: 5000}, async () => {
        const requests = [];
        const ui = chat(kind, async url => {
            const after = Number(new URL(url, 'https://shop.example').searchParams.get('after'));
            requests.push(after);
            return response({messages: [message(after + 1, 'staff', `page ${after + 1}`)], unread: 3 - after, has_more: after < 2});
        });
        await tick();
        assert.deepEqual(requests, [0, 1, 2]);
        assert.deepEqual(lines(ui.log), ['page 1', 'page 2', 'page 3']);
    });

    test(`${kind}: a continuous history is bounded to five pages per poll`, {timeout: 5000}, async () => {
        let reads = 0;
        chat(kind, async () => response({messages: [message(++reads, 'staff', 'new')], has_more: true}));
        await tick();
        assert.equal(reads, 5);
    });

    test(`${kind}: a send during polling cannot skip an earlier reply`, {timeout: 5000}, async () => {
        const pendingPoll = deferred();
        let reads = 0;
        const own = message(3, kind === 'admin' ? 'staff' : 'client', 'my new message');
        const ui = chat(kind, async (_, options) => {
            if (options?.method === 'POST') return response({ok: true, message: own});
            reads++;
            return reads === 1 ? pendingPoll.promise : response({messages: [], unread: 0});
        });
        ui.text.value = own.text;
        await ui.submit();
        pendingPoll.resolve(response({messages: [message(1, 'client', 'first'), message(2, 'staff', 'unseen reply')], unread: 0}));
        await tick();
        assert.deepEqual(lines(ui.log), ['first', 'unseen reply', own.text]);
    });

    test(`${kind}: failed send keeps the draft and allows a retry`, {timeout: 5000}, async () => {
        let posts = 0;
        const ui = chat(kind, async (_, options) => {
            if (options?.method !== 'POST') return response({messages: [], unread: 0});
            posts++;
            return response(posts === 1 ? {ok: false, error: 'Слишком часто'} : {ok: true, message: message(7, 'staff', 'retry')});
        });
        ui.text.value = 'retry';
        await ui.submit();
        assert.equal(ui.text.value, 'retry');
        assert.match(ui.error.textContent, /Слишком часто/);
        await ui.submit();
        assert.equal(ui.text.value, '');
        assert.equal(posts, 2);
    });

    test(`${kind}: duplicate clicks do not send twice; a new draft survives`, {timeout: 5000}, async () => {
        const pendingSend = deferred();
        let posts = 0;
        const ui = chat(kind, async (_, options) => {
            if (options?.method !== 'POST') return response({messages: [], unread: 0});
            posts++;
            return pendingSend.promise;
        });
        ui.text.value = 'first draft';
        const sending = ui.submit();
        await ui.submit();
        ui.text.value = 'second draft';
        pendingSend.resolve(response({ok: true, message: message(5, 'staff', 'first draft')}));
        await sending;
        assert.equal(posts, 1);
        assert.equal(ui.text.value, 'second draft');
    });

    test(`${kind}: a lost response does not falsely claim the message was not delivered`, {timeout: 5000}, async () => {
        const ui = chat(kind, async (_, options) => {
            if (options?.method !== 'POST') return response({messages: [], unread: 0});
            throw new TypeError('Failed to fetch');
        });
        ui.text.value = 'keep this';
        await ui.submit();
        assert.equal(ui.text.value, 'keep this');
        assert.match(ui.error.textContent, /могло уже дойти/);
        assert.doesNotMatch(ui.error.textContent, /Failed to fetch|Сообщение не отправлено/);
    });

    test(`${kind}: proxy timeouts and unexpected JSON cannot confirm a rejection`, {timeout: 5000}, async () => {
        for (const result of [response({error: 'upstream timeout'}, 504), response({ok: false}, 500), response(null), response({ok: true})]) {
            const ui = chat(kind, async (_, options) => options?.method === 'POST' ? result : response({messages: [], unread: 0}));
            ui.text.value = 'keep this too';
            await ui.submit();
            assert.equal(ui.text.value, 'keep this too');
            assert.match(ui.error.textContent, /могло уже дойти/);
            assert.doesNotMatch(ui.error.textContent, /Сообщение не отправлено/);
        }
    });
}

test('send acknowledgements do not advance the read cursor; overlapping batches render once', () => {
    const context = vm.createContext({});
    context.window = context;
    vm.runInContext(timelineSource, context);
    const log = element();
    const timeline = new context.PartsChatTimeline(log, row => row);
    timeline.show(message(205, 'client', 'sent'));
    assert.equal(timeline.cursor, 0);
    const firstPage = Array.from({length: 200}, (_, n) => message(n + 1, 'staff', String(n + 1)));
    timeline.receive(firstPage);
    assert.equal(timeline.cursor, 200);
    timeline.receive([message(199, 'staff', 'overlap'), ...Array.from({length: 5}, (_, n) => message(n + 201, 'staff', String(n + 201)))]);
    assert.equal(timeline.cursor, 205);
    assert.equal(log.children.length, 205);
    assert.deepEqual(log.children.map(row => row.id), Array.from({length: 205}, (_, n) => n + 1));
});
