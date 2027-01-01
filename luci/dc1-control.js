'use strict';
'require view';
'require rpc';

var state = rpc.declare({ object: 'dc1-control', method: 'state' });
var logs = rpc.declare({ object: 'dc1-control', method: 'logs' });
var change = rpc.declare({
    object: 'dc1-control', method: 'change', params: ['action', 'payload']
});

return view.extend({
    render: function() {
        var panel = E('iframe', {
            title: 'DC1 插排控制台',
            style: 'width:100%;height:78vh;border:0;',
            src: L.resource('dc1-control/index.html') + '?v=1.2.2'
        });
        panel.dc1Request = async function(action, payload) {
            var reply = action === 'state' ? await state() : action === 'logs' ? await logs() : await change(action, JSON.stringify(payload));
            if (reply.error) throw new Error(reply.error);
            return reply;
        };
        return panel;
    },
    handleSaveApply: null,
    handleSave: null,
    handleReset: null
});
