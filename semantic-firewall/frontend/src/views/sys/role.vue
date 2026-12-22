<!-- eslint-disable space-before-function-paren -->
<!-- eslint-disable vue/html-indent -->
<template>
  <div>
    <!--搜索栏-->
    <el-card id="search">
      <el-row>
        <el-col :span="20">
          <el-input
            v-model="searchModel.roleName"
            placeholder="规则内容"
            clearable
          />
          <el-button
            type="primary"
            round
            icon="el-icon-search"
            @click="getRoleList"
            >查询</el-button
          >
        </el-col>
        <el-col :span="4" align="right">
          <el-button
            type="primary"
            icon="el-icon-plus"
            circle
            @click="openEditUI(null)"
          />
        </el-col>
      </el-row>
    </el-card>

    <!--结果列表-->
    <el-card>
      <el-table :data="roleList" stripe style="width: 100%; height: 100%">
        <el-table-column
          prop="roleId"
          label="规则ID"
          flex
          align="center"
          fixed=""
        >
          <template slot="header" slot-scope="{ column }">
            <div class="header-cell-center">{{ column.label }}</div>
          </template>
          <template slot-scope="scope">
            <div class="content-cell-center">
              {{
                (searchModel.pageNo - 1) * searchModel.pageSize +
                scope.$index +
                1
              }}
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="roleName" label="规则内容" width="900">
          <template slot-scope="scope">
            <div class="cell-content">{{ scope.row.roleName }}</div>
          </template>
          <template slot="header" slot-scope="{ column }">
            <div class="header-cell-center">{{ column.label }}</div>
          </template>
        </el-table-column>
        <el-table-column prop="roleDesc" label="规则描述" />
        <el-table-column prop="roleStartTime" label="创建时间" width="100" />
        <el-table-column prop="roleTime" label="上一次更新时间" width="100" />
        <el-table-column label="操作" width="120" fixed="right">
          <template slot="header" slot-scope="{ column }">
            <div class="header-cell-center">{{ column.label }}</div>
          </template>
          <template slot-scope="scope">
            <el-button
              type="primary"
              icon="el-icon-edit"
              circle
              @click="openEditUI(scope.row.roleId)"
            />
            <el-button
              type="danger"
              icon="el-icon-delete"
              circle
              @click="deleteRole(scope.row)"
            />
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!--分页组件-->
    <el-pagination
      :current-page="searchModel.pageNo"
      :page-sizes="[5, 10, 20, 50]"
      :page-size="searchModel.pageSize"
      layout="total, sizes, prev, pager, next, jumper"
      :total="total"
      @size-change="handleSizeChange"
      @current-change="handleCurrentChange"
    />

    <!--规则信息编辑对话框-->
    <el-dialog
      :title="title"
      :visible.sync="dialogFormVisible"
      @close="clearForm"
    >
      <el-form ref="roleFormRef" :model="roleForm" :rules="rules">
        <el-form-item
          label="规则内容"
          prop="roleName"
          :label-width="formLabelWidth"
        >
          <el-input v-model="roleForm.roleName" autocomplete="off" />
        </el-form-item>
        <el-form-item
          label="规则描述"
          prop="roleDesc"
          :label-width="formLabelWidth"
        >
          <el-input v-model="roleForm.roleDesc" autocomplete="off" />
        </el-form-item>
      </el-form>
      <div slot="footer" class="dialog-footer">
        <el-button @click="dialogFormVisible = false">取 消</el-button>
        <el-button type="primary" @click="saveRole">确 定</el-button>
      </div>
    </el-dialog>
  </div>
</template>

<script>
import roleApi from '@/api/ruleManager'
export default {
  data () {
    return {
      formLabelWidth: '130px',
      roleForm: {},
      dialogFormVisible: false,
      title: '',
      total: 0,
      searchModel: {
        pageNo: 1,
        pageSize: 10
      },
      roleList: [],
      rules: {
        roleName: [
          { required: true, message: '请输入规则内容', trigger: 'blur' },
          {
            min: 3,
            max: 500,
            message: '长度在 3 到 500 个字符',
            trigger: 'blur'
          }
        ],
        roleDesc: [
          { required: true, message: '请输入规则描述', trigger: 'blur' },
          {
            min: 3,
            max: 50,
            message: '长度在 3 到 50 个字符',
            trigger: 'blur'
          }
        ]
      }
    }
  },
  created () {
    this.getRoleList()
  },
  methods: {
    formatSqlRule (role) {
      // 使用正则表达式匹配关键词，并添加样式
      const formattedRoleName = role.roleName
        .replace(/\bwhen\b/gi, '<span class="keyword-when">when</span>')
        .replace(/\bthen\b/gi, '<span class="keyword-then">then</span>')
        .replace(/\bend\b/gi, '<span class="keyword-end">end</span>')
      console.log('Formatted HTML:', formattedRoleName) // 添加调试输出
      return `<div class="formatted-sql-rule">${formattedRoleName}</div>`
    },

    deleteRole (role) {
      this.$confirm(`您确认删除规则 ${role.roleName} 吗?`, '提示', {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'warning'
      })
        .then(() => {
          roleApi.deleteRoleById(role.roleId).then((response) => {
            this.$message({
              type: 'success',
              message: response.message
            })
            this.getRoleList()
          })
        })
        .catch(() => {
          this.$message({
            type: 'info',
            message: '已取消删除'
          })
        })
    },

    saveRole () {
      // 触发表单验证
      this.$refs.roleFormRef.validate((valid) => {
        if (valid) {
          // 传输数据给后台
          roleApi.saveRole(this.roleForm).then((response) => {
            // 成功提示
            this.$message({
              message: response.message,
              type: 'success'
            })
            // 关闭对话框
            this.dialogFormVisible = false
            // 刷新表格
            this.getRoleList()
          })
        } else {
          console.log('error submit!!')
          return false
        }
      })
    },
    clearForm () {
      this.roleForm = {}
      this.$refs.roleFormRef.clearValidate()
    },
    openEditUI (id) {
      if (id == null) {
        this.title = '新增规则'
        this.dialogFormVisible = true
      } else {
        this.title = '修改规则'
        // 根据id查询规则数据
        roleApi.getRoleById(id).then((response) => {
          this.roleForm = response.data
        })
        this.dialogFormVisible = true
      }
    },
    handleSizeChange (pageSize) {
      this.searchModel.pageSize = pageSize
      this.getRoleList()
    },
    handleCurrentChange (pageNo) {
      this.searchModel.pageNo = pageNo
      this.getRoleList()
    },
    getRoleList () {
      roleApi.getRoleList(this.searchModel).then((response) => {
        this.roleList = response.data.rows
        this.total = response.data.total
      })
    }
  }
}
</script>

<style >
.content-cell-center {
  text-align: center;
  line-height: 40px; /* 根据实际需要设置合适的行高 */
}
.header-cell-center {
  text-align: center;
}
#search .el-input {
  width: 200px;
  margin-right: 10px;
}
.el-dialog .el-input {
  width: 85%;
}

.keyword-when {
  color: #00f;
}

.keyword-then {
  color: #0f0;
}

.keyword-end {
  color: #f00;
}

.formatted-sql-rule {
  font-family: monospace; /* 使用等宽字体显示SQL语句 */
  white-space: pre-line; /* 保留换行符 */
}
</style>
