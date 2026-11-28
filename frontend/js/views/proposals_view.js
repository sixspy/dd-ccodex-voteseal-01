window.VSProposals = {
  data() {
    return {
      rows: [], err: "", detail: null,
      readiness: [], allReady: null,
      showTable: false, freezeTable: [],
      form: { code: "", council_id: 1, title: "", body: "", calldata_digest: "", note: "" },
      pub: { snapshot_id: 1, voting_secs: 3600 }
    };
  },
  async mounted(){ await this.load(); await this.loadReadiness(); },
  methods: {
    async load(){ try{ this.rows = await VSApi.proposals(); this.err=""; } catch(e){ this.err=e.message; } },
    async loadReadiness(){
      try{
        const r = await VSApi.readinessProposals();
        this.readiness = r.items; this.allReady = r.all_ready; this.err="";
      } catch(e){ this.err=e.message; }
    },
    async toggleTable(){
      try{
        if(!this.showTable){ const r = await VSApi.freezePublishTable(); this.freezeTable = r.rows; }
        this.showTable = !this.showTable;
      } catch(e){ this.err=e.message; }
    },
    readyOf(id){ return this.readiness.find(x => x.proposal_id === id) || null; },
    fmt(ts){ return ts ? new Date(ts*1000).toLocaleString() : "—"; },
    async create(){ try{ await VSApi.createProposal(this.form); await this.load(); await this.loadReadiness(); } catch(e){ this.err=e.message; } },
    async open(id){ try{ this.detail = await VSApi.getProposal(id); } catch(e){ this.err=e.message; } },
    async publish(id){
      try{
        await VSApi.publishProposal(id, this.pub);
        this.err=""; await this.load(); await this.loadReadiness(); await this.open(id);
      } catch(e){ this.err=e.message; }
    },
    async tally(id){ try{ await VSApi.tallyProposal(id); await this.load(); await this.loadReadiness(); await this.open(id); } catch(e){ this.err=e.message; } },
    async cancel(id){ try{ await VSApi.cancelProposal(id); await this.load(); await this.loadReadiness(); } catch(e){ this.err=e.message; } },
  },
  template: `
  <div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="panel">
      <h2>挂票齐套核验（独立核验台）</h2>
      <p class="msg" :class="allReady ? 'ok' : 'err'">
        投票态提案齐套总判定：{{ allReady === true ? "真绿（票源均已冻结）" : "存在假绿/未齐套（未冻结快照不得挂票）" }}
      </p>
      <div class="table-wrap">
        <table>
          <thead><tr><th>提案号</th><th>提案状态</th><th>票源快照</th><th>快照状态</th><th>冻结时刻</th><th>齐套</th><th>原因</th></tr></thead>
          <tbody>
            <tr v-for="x in readiness" :key="x.proposal_id">
              <td>{{ x.proposal_code }}</td>
              <td>{{ x.proposal_status }}</td>
              <td>{{ x.snapshot_code || "未绑定" }}</td>
              <td><span class="tag" :class="x.snapshot_status==='frozen'?'ok':(x.snapshot_status?'warn':'bad')">{{ x.snapshot_status || "缺失" }}</span></td>
              <td>{{ fmt(x.frozen_at) }}</td>
              <td><span class="tag" :class="x.ready?'ok':'bad'">{{ x.ready ? "齐套" : "不齐套" }}</span></td>
              <td><span v-for="(rsn,i) in x.reasons" :key="i" class="msg err" style="display:block">{{ rsn }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
      <button class="btn ghost" style="margin-top:0.5rem" @click="toggleTable">{{ showTable ? "收起" : "打开" }}冻结时刻×公示提案号对照表</button>
      <div class="table-wrap" v-if="showTable" style="margin-top:0.5rem">
        <table>
          <thead><tr><th>公示提案号</th><th>提案状态</th><th>快照号</th><th>冻结时刻</th><th>公示时刻</th><th>账实</th></tr></thead>
          <tbody>
            <tr v-for="t in freezeTable" :key="t.proposal_id">
              <td>{{ t.proposal_code }}</td><td>{{ t.proposal_status }}</td><td>{{ t.snapshot_code || "—" }}</td>
              <td>{{ fmt(t.frozen_at) }}</td><td>{{ fmt(t.published_at) }}</td>
              <td><span class="tag" :class="t.ready?'ok':'bad'">{{ t.ready ? "符" : "不符" }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <div class="panel">
      <h2>起草提案</h2>
      <div class="form-row">
        <div class="field"><label>编号</label><input v-model="form.code" /></div>
        <div class="field"><label>议事会</label><input type="number" v-model.number="form.council_id" /></div>
        <div class="field"><label>标题</label><input v-model="form.title" /></div>
        <div class="field"><label>调用摘要</label><input v-model="form.calldata_digest" /></div>
      </div>
      <div class="field"><label>正文</label><textarea v-model="form.body"></textarea></div>
      <button class="btn" @click="create">保存草稿</button>
    </div>
    <div class="panel">
      <h2>提案列表</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>编号</th><th>标题</th><th>状态</th><th>票源冻结态</th><th>赞成/反对/弃权</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td>{{ r.code }}</td><td>{{ r.title }}</td>
              <td><span class="tag">{{ r.status }}</span></td>
              <td>
                <template v-if="readyOf(r.id)">
                  <span class="tag" :class="readyOf(r.id).ready?'ok':'bad'">
                    {{ readyOf(r.id).snapshot_status || "未绑" }} · {{ readyOf(r.id).ready ? "齐套" : "不齐套" }}
                  </span>
                </template>
                <span v-else>—</span>
              </td>
              <td>{{ r.yes_power }} / {{ r.no_power }} / {{ r.abstain_power }}</td>
              <td>
                <button class="btn ghost" @click="open(r.id)">打开</button>
                <button class="btn ghost" v-if="r.status==='draft'" @click="publish(r.id)">公示投票</button>
                <button class="btn ghost" v-if="r.status==='voting'" @click="tally(r.id)">计票</button>
                <button class="btn ghost" v-if="['draft','voting'].includes(r.status)" @click="cancel(r.id)">取消</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="form-row" style="margin-top:0.75rem">
        <div class="field"><label>公示用快照 ID（须先冻结）</label><input type="number" v-model.number="pub.snapshot_id" /></div>
        <div class="field"><label>投票秒数</label><input type="number" v-model.number="pub.voting_secs" /></div>
      </div>
    </div>
    <div class="panel" v-if="detail">
      <h2>提案详情 {{ detail.code }}</h2>
      <p>{{ detail.body }}</p>
      <p>调用摘要：{{ detail.calldata_digest }} · 快照 {{ detail.snapshot_id }}</p>
    </div>
  </div>`
};
