# Stalwart 作为 Re8ch Org 基础服务

状态：历史消费者方案，服务目标已由 [Atlantic 独有邮件服务契约](ATLANTIC-SERVICE-CONTRACT.md)
取代。下文不再授权平台产品扩展或决定邮件运行时所有权；已有用户绑定和消费者在审查交接前
保持兼容。邮件服务整顿只以 Atlantic 的运行、数据、交付和真实收发验收为目标。

## 所有权与产品边界

- 服务发布者和资源所有者是 **Re8ch** 组织 (`tenantRef: re8ch`)，不是 Re8ch Admin。
- Re8ch Admin 仅保留服务器、域名、证书、全局策略、灾备和平台凭据等基础设施管理。
- 账户实例属于 Re8ch Org 下的具体用户或显式共享主体；Org membership 本身不自动授予
  其他成员邮箱内容访问权。
- Personal Org 可以作为受支持目标，但必须创建独立实例/绑定，不能借用 Admin 邮箱。
- Stalwart 留在 Atlantic，通过公网 `id.re8ch.com`、`mail.re8ch.com` 提供服务；普通消费
  不依赖 AmongCluster。

## 服务模型

发布一个 live service class：`collaboration.stalwart.v1`。

一个 ServiceInstance 表示一个 Stalwart 账户及其邮件、日历、通讯录、文件和配额。
创建流程动态执行，不要求为每个账户修改 GitOps：

1. Re8ch Org active member 调用 `service_instance_plan`。创建本人账户时省略
   `identityUserRef`，tenant-mcp 必须用已验证会话的稳定 subject 绑定本人，客户端不得
   查询、复制或猜测身份 UUID；Org operator 为其他 active member 创建时才显式提供
   `identityUserRef`。
2. 计划解析账户地址策略、现有账户冲突、配额、保留期、计量影响和授权状态。
3. 使用稳定 idempotency key 创建实例；provider controller 调用受限管理适配器创建账户。
4. 用户通过 User Hub SSO 建立个人 `collaboration_connection`。
5. ServiceBinding 将账户实例与当前 subject 绑定；共享账户另走 Stalwart 原生 ACL。

同一 tenant、subject 和精确 scope 集合必须复用已有 Ready Binding；短期 access token
到期表示需要服务端 refresh，不得把仍有有效 refresh grant 的 Binding 对外显示为
`Expired`。清理历史连接必须是显式操作，只删除同一 owner 下已撤销、重新授权失败或授权
窗口已经结束的记录，并保留当前 Ready Binding。普通 `list` 不得隐式删除连接。

创建账户与使用账户是两个独立授权面：创建需要服务实例权限；读取邮件、日历、联系人、
文件或执行用户操作需要用户自己的 connection 和 scope。

实例消费使用两个长期稳定的 Re8ch 工具：`service_instance_capabilities` 根据
ServiceInstance 的 service class 和当前用户的 Ready binding 实时返回 provider 操作及
输入 schema；`service_instance_invoke` 调用其中一个精确操作。调用方不能选择 provider
origin、替换 binding 或取得 credential，tenant-mcp 在服务端绑定 tenant、subject、实例、
binding 和已授予 scope。Stalwart 新增正式接口时只需由 provider 发布能力，无需为每个接口
增加 Re8ch 顶层工具或修改 GitOps；现有显式 Stalwart 工具作为兼容入口保留。

## Agent 工具源码和交付边界

Stalwart 的 JMAP、CalDAV、CardDAV、WebDAV、Sieve 和管理 API 适配源码及兼容性
基线归 `8iops/stalwart-agent-tools`。ConnecTool 聚合其 MCP 工具，ToolHive 隔离并运行
不可变制品；`8iops/agent-gitops` 只保存镜像及契约 digest、ToolHive publication、
策略和 Secret 引用、探针与回滚声明。

本仓库只拥有 `collaboration.stalwart.v1` 服务类、租户 grant、ServiceInstance、
用户 connection 的不透明引用、调用授权和中立计量。迁移期间现有 tenant-mcp 适配器
保持兼容，直到独立工具通过同一测试账户、scope、资源 ACL 和真实 PublicEdge 路径的
等价验收。不得把 ServiceInstance、用户绑定、provider token、邮件内容或账户专属状态
复制到 GitOps。

普通消费从主集群通过 Stalwart 的稳定 PublicEdge endpoint 访问 Atlantic。独立工具
不能以 AmongCluster 作为 Kubernetes 控制、凭据或通用 provider 代理。

## CLI 能力

产品目标是覆盖 Stalwart CLI 的全部正式能力，但不能提供任意 shell 或未审计 argv
passthrough。每个 CLI 能力必须映射为类型化 action：

- Account、Domain、Group、List、Role、Principal 生命周期。
- 配额、别名、成员关系、权限和凭据轮换。
- 导入、导出、维护、队列、报表、配置查询及官方支持的运维动作。
- 邮件、日历、通讯录、文件等用户协议操作继续通过 JMAP/CalDAV/CardDAV/WebDAV 工具。

能力按风险分层：

| 层级 | 范围 | 授权 |
| --- | --- | --- |
| user | 本人账户数据和偏好 | 用户 connection + scope |
| org-operator | Re8ch Org 拥有的账户创建、停用、配额和共享关系 | Org operator/admin + plan/apply |
| platform | 域、服务器全局配置、证书、恢复与灾备 | Re8ch Admin 平台目录 |

所谓“CLI 一切功能”是覆盖全部功能语义，不是把 recovery token、CLI 字符串或任意 provider
origin 交给模型。所有写操作必须先计划，使用 plan hash、预期状态和幂等键；未知结果先读回。

## Bifurcate 用量事实

Bifurcate 记录中立、不可变的 UsageEvent；不保存价格，也不直接记账。Billing 按稳定 meter
映射价格。所有事件由验证后的 `tenantRef`、ServiceInstance UID、accountRef 和 operationRef
关联，禁止接受调用方自报租户。

首批 meter：

| meter | unit | 采集来源 |
| --- | --- | --- |
| `stalwart.account.active` | account-hour | provider controller 定期快照 |
| `stalwart.storage.logical` | byte-hour | Stalwart account quota/usage |
| `stalwart.mail.ingress` | message / byte | Stalwart metrics/投递事件 |
| `stalwart.mail.egress` | message / byte | Stalwart metrics/队列结果 |
| `stalwart.jmap.request` | request | tenant tool telemetry |
| `stalwart.calendar.operation` | operation | calendar tool/provider audit |
| `stalwart.contacts.operation` | operation | contacts tool/provider audit |
| `stalwart.files.transfer` | byte | DAV adapter bounded byte counter |
| `stalwart.admin.operation` | operation | 类型化 CLI 管理适配器 |

事件保持 `pricingApplied=false`、`accountingPosted=false`。正文、主题、收件人、联系人、日程内容、
文件名、token 和完整工具参数不得进入 UsageEvent。重复 provider 回调按稳定事件键去重；累计量
必须记录采样窗口和单调游标，避免重启后重复计费。

## 生命周期和保留

- Suspend：停止新登录和写入，保留数据并继续记录适用的存储 meter。
- Resume：恢复同一账户，不创建重复身份。
- Delete：软删除 ServiceInstance；账户进入可配置保留期，期满后才执行 provider 清理。
- Revoke binding：立即停止 AI 工具访问，但不删除账户和邮件。
- Org membership revoked：所有该 subject 的新调用失败；共享资源由原生 ACL 与组织策略处理。

## 发布与验收门槛

1. `service_catalog_list` 返回 live `collaboration.stalwart.v1`，不是 intent-only 声明。
2. 使用 Re8ch Org 普通测试用户完成创建、重复创建幂等、SSO 绑定、Mail/Calendar/Contacts 使用。
3. Admin 身份不能作为 Re8ch 账户所有权替代；跨用户、跨 Org connectionRef 必须拒绝。
4. 覆盖每个正式 CLI action 的 schema、权限、plan/apply、审计和 provider readback。
5. UsageEvent 对 active account、storage、协议请求和管理动作完成去重与租户归属验证。
6. Billing 只消费 meter；价格变化不重写 Bifurcate 历史事实。
7. 公网 Atlantic 故障、provider timeout、未知写结果和撤销后访问均有真实验收。
8. GitHub checks、Cloud SSA 发布、实际 provider 状态和插件 `tools/call` 均通过后才标记 Ready。


## 托管应用密码的通讯录和日历授权

授权服务在 credential-broker 托管的应用密码对象中投影 `collaborationGrant`。
只有经过批准且处于 Ready 状态的绑定可以参与计算。投影包含现有租户、主体、
工作负载主体、实例 UID、原生账户 ID、提供方凭据引用、授权范围和到期时间。
当前只支持主体与工作负载主体相同的自用授权。租户在服务实例中填写的参数和
注解不会改变授权。投影不得写入 Git。部署本次能力不会登记或批准任何账号。

控制器逐个核对实例及账户。对应授权存在时，托管应用密码的原有邮箱权限保留。
`contacts.read` 支持获取地址簿、查询和读取联系人。`contacts.write` 允许创建和更新
联系人。`calendar.read` 允许读取日历属性。`calendar.subscribe` 通过 Stalwart
的 [jmapCalendarUpdate 权限](https://stalw.art/docs/ref/permissions/) 修改当前用户的
订阅状态。该原生权限也允许更新其他有权修改的日历属性，因此对调用方只开放
检查过的订阅工具。应用密码由提供方保管。

授权到期前，应用密码的有效期不会超过授权截止时间。投影被撤销、过期或与账户
不匹配时，控制器在下次核对时恢复原有邮箱权限。控制器复用已持久化的有效密码，
需要换发时先确认新凭据已写入托管存储再撤销上一份。授权服务仍须独立核对当前的
绑定和实际共享权限，不能仅凭完成了应用密码换发就标记工具可用。
