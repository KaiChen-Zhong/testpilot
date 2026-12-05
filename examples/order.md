# 订单确认和取消

- ORD-QTY：数量必须为整数，允许范围为 1 到 10，包含两端。其他类型和越界数量应拒绝。
- ORD-CANCEL：只允许从 confirmed 发起取消。从 cancelled 重复取消遵循幂等语义。从 draft 取消应拒绝。
