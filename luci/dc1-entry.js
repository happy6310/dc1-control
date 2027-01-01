'use strict';
'require view';

return view.extend({
    render: function() {
        var url = 'http://' + window.location.hostname + ':8788/';
        return E('div', { 'class': 'cbi-map' }, [
            E('h2', {}, 'DC1 插排控制台'),
            E('p', {}, '独立控制台支持设备管理、定时任务、操作日志及配置导入导出。'),
            E('p', {}, E('a', {
                'class': 'cbi-button cbi-button-action',
                href: url, target: '_blank', rel: 'noopener'
            }, '打开独立控制台')),
            E('p', {}, url),
            E('p', {}, '此地址适用于家庭内网；外网请使用已配置的 HTTPS 入口。')
        ]);
    },
    handleSaveApply: null,
    handleSave: null,
    handleReset: null
});
