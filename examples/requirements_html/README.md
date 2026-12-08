# 结构示例

这些是合成的输入结构，不含企业数据、目录或凭据。不要在此目录写入真实runtime、profiles或反馈库；复制到私有目录后补充正式index/runtime和model配置。

需要直接可运行的示范时，从仓库根执行：

```sh
python scripts/demo_requirements_html.py --output var/html-demo --approve-demo
```

该命令使用合成目录、固定模型提案、示例审核意见和本地 SQLite。输出标记为 `synthetic`。正式使用见[工作台部署手册](../../deployment/README.md#excel--html-工作台)。
