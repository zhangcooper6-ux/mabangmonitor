# 通用多场景 MySQL 订单监控与自动动作执行系统

这是一个轻量级、可配置、高扩充能力的通用订单监控系统。程序定期轮询数据库，根据不同的**配置场景（Scenario）**识别特定状态的订单，并自动触发对应的**动作（Action）**，例如发送飞书机器人通知或调用 HTTP API 执行业务动作。

---

## 🌟 核心特性

1. **场景化配置（Config Driven）**：通过 `config.yaml` 灵活定义查询 SQL 和触发逻辑，增加监控场景无需修改代码。
2. **多 Action 组合能力**：一个场景支持绑定多个动作（例如：大额订单同时发送飞书通知并调用外部 API 登记）。
3. **订单处理防重机制（De-duplication）**：基于 `ScenarioName + OrderID` 的状态持久化机制，确保每个订单在特定场景下只被处理一次。
4. **飞书机器人集成**：支持卡片消息（Rich Card）和纯文本消息展示，参数化模板渲染。
5. **通用 HTTP API 联动**：支持 `GET/POST/PUT` 请求，自动使用订单字段进行 JSON/Text Body 填充。

---

## 📁 目录结构

```text
d:\mabangmonitor
├── config.yaml          # 全局配置与场景定义文件
├── db_manager.py       # MySQL 数据库连接池与查询模块
├── dedup.py            # 防重处理与状态持久化模块
├── action_handler.py   # Action 处理（飞书通知、HTTP API）
├── main.py             # 监控主入口与轮询引擎
├── test_monitor.py     # 单元测试文件
└── requirements.txt    # 项目依赖包
```

---

## 🛠️ 安装与快速使用

### 1. 安装依赖

确保运行环境为 Python 3.8+，执行以下命令安装所需依赖：

```bash
pip install -r requirements.txt
```

### 2. 修改配置 `config.yaml`

编辑 `config.yaml`，填入具体的数据库连接信息和场景配置：

```yaml
db:
  host: "127.0.0.1"
  port: 3306
  user: "your_user"
  password: "your_password"
  database: "shop_db"
  charset: "utf8mb4"

monitor:
  interval_seconds: 60       # 轮询扫描间隔（单位：秒）
  dedup_file: "processed_orders.json"  # 防重存储记录文件路径

scenarios:
  - name: "timeout_unpaid_warning"
    description: "未支付超过30分钟订单提醒"
    enabled: true
    sql: >
      SELECT order_sn, user_id, total_amount, create_time 
      FROM orders 
      WHERE status = 'UNPAID' AND create_time < NOW() - INTERVAL 30 MINUTE
    actions:
      - type: "feishu"
        webhook_url: "https://open.feishu.cn/open-apis/bot/v2/hook/xxx-xxx-xxx"
        msg_type: "interactive"
        title: "⚠️ 订单支付超时告警"
        template: |
          **订单号**: {order_sn}
          **用户ID**: {user_id}
          **金额**: ¥{total_amount}
          **创建时间**: {create_time}

  - name: "auto_refund_audit_api"
    description: "待审核退款订单触发第三方接口处理"
    enabled: true
    sql: >
      SELECT order_sn, user_id, refund_amount 
      FROM orders 
      WHERE status = 'REFUND_PENDING'
    actions:
      - type: "api"
        url: "https://api.yourcompany.com/v1/refund/notify"
        method: "POST"
        headers:
          Content-Type: "application/json"
          Authorization: "Bearer your_token_here"
        body_template: |
          {
            "orderSn": "{order_sn}",
            "userId": "{user_id}",
            "amount": {refund_amount}
          }
```

### 3. 启动程序

单轮运行或守护进程轮询：

```bash
python main.py
```

---

## 🔧 自定义扩展指导

* **增加新场景**：只需在 `config.yaml` 的 `scenarios` 下添加新的名称、SQL 查询及 Actions。
* **增加新 Action 类型**：如钉钉通知、微信企业号通知或邮件通知，只需在 `action_handler.py` 的 `ActionHandler` 中新增静态处理方法并在 `execute` 中挂载即可。
