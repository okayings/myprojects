<script setup>
defineProps({ status: Object })
</script>
<template>
  <article class="panel">
    <div class="panel-head">
      <div>
        <h2>身份与设备</h2>
        <p>当前身份属性及终端探针回传信息</p>
      </div>
      <el-tag :type="status?.device_info?.os ? 'success' : 'info'" effect="plain">{{
        status?.device_info?.os ? '探针在线' : status ? '探针未连入' : '等待同步'
      }}</el-tag>
    </div>
    <div class="panel-body kv">
      <div>
        <span>角色</span><b>{{ status?.attributes?.role ?? '—' }}</b>
      </div>
      <div>
        <span>所属部门</span><b>{{ status?.attributes?.department ?? '—' }}</b>
      </div>
      <div>
        <span>MFA 绑定</span
        ><el-tag :type="status?.mfa_bound ? 'success' : 'info'" effect="light">{{
          status ? (status.mfa_bound ? '已绑定' : '未绑定') : '未知'
        }}</el-tag>
      </div>
      <div>
        <span>操作系统</span><b>{{ status?.device_info?.os || '—' }}</b>
      </div>
      <div>
        <span>防火墙</span
        ><el-tag
          :type="
            status?.device_info?.firewall === 'ON'
              ? 'success'
              : status?.device_info?.firewall === 'OFF'
                ? 'danger'
                : 'info'
          "
          >{{
            status?.device_info?.firewall === 'ON'
              ? '已开启'
              : status?.device_info?.firewall === 'OFF'
                ? '未防护'
                : '未知'
          }}</el-tag
        >
      </div>
      <div>
        <span>磁盘加密</span
        ><el-tag
          :type="
            status?.device_info?.disk === 'ON'
              ? 'success'
              : status?.device_info?.disk === 'OFF'
                ? 'danger'
                : 'info'
          "
          >{{
            status?.device_info?.disk === 'ON'
              ? '已加密'
              : status?.device_info?.disk === 'OFF'
                ? '未加密'
                : '未知'
          }}</el-tag
        >
      </div>
    </div>
  </article>
</template>
