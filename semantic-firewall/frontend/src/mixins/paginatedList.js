import axios from 'axios'

// A list request is serialized. Foreground changes supersede old results,
// while background refreshes reuse the current request without queuing work.
export default function paginatedList(fetchPage, filters = {}) {
  return {
    data() {
      return {
        rows: [],
        total: 0,
        searchModel: { pageNo: 1, pageSize: 10, ...filters },
        loading: false,
        listError: '',
        lastUpdated: null
      }
    },
    created() {
      this._listDestroyed = false
      this._listVersion = 0
      this._listPending = false
      this._listRequest = null
    },
    beforeDestroy() {
      this._listDestroyed = true
      if (this._listCancel) this._listCancel.cancel('Page unmounted')
    },
    methods: {
      handleSizeChange(size) {
        this.searchModel.pageSize = size
        this.searchModel.pageNo = 1
        return this.refreshList()
      },
      handleCurrentChange(page) {
        this.searchModel.pageNo = page
        return this.refreshList()
      },
      applyFilters(values) {
        Object.assign(this.searchModel, values, { pageNo: 1 })
        return this.refreshList()
      },
      refreshList({ background = false } = {}) {
        if (this._listDestroyed) return Promise.resolve()
        if (!background) {
          this._listVersion += 1
          this._listPending = true
          this.loading = true
        } else if (!this._listRequest) {
          this._listPending = true
        }
        if (this._listRequest) return this._listRequest

        this._listRequest = this.processListQueue().finally(() => {
          this._listRequest = null
          if (!this._listDestroyed) this.loading = false
        })
        return this._listRequest
      },
      async processListQueue() {
        while (this._listPending && !this._listDestroyed) {
          this._listPending = false
          const version = this._listVersion
          const params = { ...this.searchModel }
          this._listCancel = axios.CancelToken.source()
          try {
            const response = await fetchPage(params, {
              cancelToken: this._listCancel.token,
              silent: true
            })
            if (this._listDestroyed || version !== this._listVersion) continue
            const data = response.data || {}
            this.rows = Array.isArray(data.rows) ? data.rows : []
            this.total = Number(data.total == null ? this.rows.length : data.total) || 0
            this.listError = ''
            this.lastUpdated = new Date()
            const lastPage = Math.max(1, Math.ceil(this.total / this.searchModel.pageSize))
            if (this.searchModel.pageNo > lastPage) {
              this.searchModel.pageNo = lastPage
              this._listPending = true
            }
          } catch (error) {
            if (!axios.isCancel(error) && !this._listDestroyed && version === this._listVersion) {
              this.listError = error.message || '无法获取列表，请重试。'
            }
          } finally {
            this._listCancel = null
          }
        }
      }
    }
  }
}
