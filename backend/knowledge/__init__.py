"""AI 知识库 + 知识图谱（Phase 1：存储层）。

本包只提供存储能力：kb_* 表的建表（db/knowledge_schema.py）、向量侧表
（knowledge/kvec.py）与访问层（knowledge/store.py）。检索融合、抽取管线、
ACL、API 路由分属后续阶段，本阶段刻意不做。

口径：知识库本身不做人格化 —— 只存客观事实与多视角标注（角色视角、用户
画像都是标注/检索信号），人格表达只属于 bot 域（backend/bot/）。

依赖方向（单向，别破坏）：
    knowledge/* → agent.memory.{vec,text} + agent.cost_tracker + db/*
禁止 import agent.tools.* / bot.* / routes.* —— 知识库是跨 Agent 与 cKunBot 的
中立存储，反向依赖会把两条线上域重新耦在一起。
"""
