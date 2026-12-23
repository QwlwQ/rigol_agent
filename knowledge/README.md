# Knowledge · 说明书证据与视觉知识

`manual_repository.py` 与 `retrieval/knowledge_retriever.py` 提供检索和来源回查入口，`retrieval/rag.py` 管理 LlamaIndex 混合索引。索引同时接收结构化操作记录和手册原文；规划器读取证据，观察器可以从证据推导待观察目标。

`visual_knowledge.py` 加载设备视觉描述，供观察器解释别名、布局和界面状态。当前帧的实际位置和状态由感知模块产生。

- [手册语料、建库、查询和提示词预览](../docs/PHASE2_MANUAL_KNOWLEDGE.md)
- [DHO804 设备数据说明](../data/knowledge/DHO804/README.md)
- [规划与现场执行](../docs/PHASE3_KNOWLEDGE_PERCEPTION.md)
