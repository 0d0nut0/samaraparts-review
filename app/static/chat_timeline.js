/* A send acknowledgement is not proof that earlier replies have been read. */
(function () {
    'use strict';
    class ChatTimeline {
        constructor(log, render) {
            this.log = log;
            this.render = render;
            this.cursor = 0;
            this.rows = new Map();
        }
        show(message) {
            if (!Number.isSafeInteger(message.id) || message.id <= 0 || this.rows.has(message.id)) return;
            const row = this.render(message);
            const next = [...this.rows.keys()].sort((a, b) => a - b).find(id => id > message.id);
            this.log.insertBefore(row, next === undefined ? null : this.rows.get(next));
            this.rows.set(message.id, row);
        }
        receive(messages) {
            for (const message of messages) {
                this.show(message);
                if (this.rows.has(message.id)) this.cursor = Math.max(this.cursor, message.id);
            }
        }
    }
    window.PartsChatTimeline = ChatTimeline;
})();
