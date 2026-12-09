"""Application package for the LKM service.

本包是本仓唯一的顶层应用包：业务域（``modules``）、共享契约（``contracts``）、
流程编排（``flows``）与基础设施底座（``config`` / ``err`` / ``db`` / ``bus`` /
``ports`` / ``storage`` / ``plugins`` 等，原独立 ``core`` 包已并入本包）都在其下。

跨仓能力一律经 ``ports_http`` 的 HTTP 缝调用——本仓任何模块都不得 import auth
（由 import-linter 契约强制）。
"""
