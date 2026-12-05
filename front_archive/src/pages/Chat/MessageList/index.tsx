import React, { memo, useEffect, useLayoutEffect, useRef } from "react";
import { ChatMessageItem } from "../../../apis/type";
import { Avatar, Progress, Collapse, Timeline, Space, Tag } from "antd";
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  CaretRightOutlined,
  InfoCircleOutlined
} from '@ant-design/icons';
import "./index.scss"
import useProgress from "../../../hooks/useProgress";
import CodeBlock from "../../../components/CodeBlock";

const { Panel } = Collapse;

interface IMessageListProps {
  messages: ChatMessageItem[],
  isLoading: boolean,
  chatId: string
}

const MessageList: React.FC<IMessageListProps> = ({ messages, isLoading, chatId }) => {

  const [progress, start, finish] = useProgress()
  const listRef = useRef<HTMLDivElement>(null)
  const firstEnterRef = useRef<string>('')

  // === 滚动逻辑 (保留原样) ===
  useLayoutEffect(() => {
    const listElement = listRef.current;
    if (listElement && messages.length) {
        let storedScrollTop;
        let scrollTop;
        if (firstEnterRef.current !== chatId) {
            storedScrollTop = sessionStorage.getItem('BioGPT___scrollTopCache_' + chatId);
            scrollTop = storedScrollTop? parseInt(storedScrollTop, 10) : listElement.scrollHeight;
            firstEnterRef.current = chatId
            listElement.scrollTop = scrollTop;
        } else {
            scrollTop = listElement.scrollHeight;
            listElement.scrollTop = scrollTop;
        }
        const handleScroll = () => {
            const currentScrollTop = listElement.scrollTop;
            sessionStorage.setItem('BioGPT___scrollTopCache_' + chatId, currentScrollTop.toString());
        };
        listElement.addEventListener('scroll', handleScroll);
        return () => {
            listElement.removeEventListener('scroll', handleScroll);
        };
    }
  }, [messages, isLoading, chatId]);

  // === 进度条逻辑 (保留原样) ===
  useEffect(() => {
    if (isLoading) {
      start()
    } else {
      finish()
    }
  }, [isLoading]);

  // === 【修改 1】完善解析函数 ===
  const parseCodeRes = (codeRes: string | undefined | null) => {
    // 初始化默认返回结构
    if (!codeRes) return { trace: [], result: '', summary: '' };

    const logMarker = "=== Analysis Process Log ===";
    const resultMarker = "=== Execution Result ===";
    const summaryMarker = "=== Result Summary ==="; // 定义新的分隔符

    let traceStr = '';
    let resultStr = '';
    let summaryStr = '';

    let remaining = codeRes;

    // 1. 先尝试提取 Summary (通常在最后)
    if (remaining.includes(summaryMarker)) {
        const parts = remaining.split(summaryMarker);
        // parts[0] 是前面所有的内容(Log + Result)
        remaining = parts[0];
        // parts[1] 是 Summary
        summaryStr = parts[1].trim();
    }

    // 2. 再提取 Result 和 Log
    if (remaining.includes(resultMarker)) {
        const parts = remaining.split(resultMarker);
        // parts[1] 是 Result
        resultStr = parts[1].trim();

        // parts[0] 可能是 Log，也可能包含 LogMarker
        if (parts[0].includes(logMarker)) {
             traceStr = parts[0].replace(logMarker, '').trim();
        }
    } else {
        // 兼容旧数据或格式异常情况
        if (remaining.includes(logMarker)) {
             traceStr = remaining.replace(logMarker, '').trim();
        } else {
             // 如果没有任何标记，默认当做结果
             resultStr = remaining.trim();
        }
    }

    const traceLines = traceStr ? traceStr.split('\n').filter(line => line.trim() !== '') : [];

    return { trace: traceLines, result: resultStr, summary: summaryStr };
  };

  return (
    <div className={'message-list'} ref={listRef}>
      {
        messages.map((msg, index) => {
          // === 【修改 2】解构出 summary 变量 ===
          // 注意这里增加了 summary
          const { trace, result, summary } = msg.type === 'model'
              ? parseCodeRes(msg.codeRes)
              : { trace: [], result: '', summary: '' };
          const hasDiagnosticError = /error|fail|missing|exception/i.test(result) || trace.some((line) => /error|fail|missing|exception/i.test(line));

          switch (msg.type) {
            case "model":
              return (
                <div className={'model'} key={msg.id || index}>
                  <Avatar className={'model-logo'} src="https://api.dicebear.com/7.x/miniavs/svg?seed=1" />
                  <div className={'model-resp'}>

                    {/* 1. Diagnostics */}
                    {trace.length > 0 && (
                      <div style={{ marginBottom: '10px', width: '100%' }}>
                        <Collapse
                          ghost
                          size="small"
                          defaultActiveKey={hasDiagnosticError ? ['trace'] : []}
                          expandIcon={({ isActive }) => <CaretRightOutlined rotate={isActive ? 90 : 0} style={{ color: '#64748b' }} />}
                        >
                          <Panel
                            header={
                              <Space>
                                <InfoCircleOutlined style={{ color: '#64748b' }}/>
                                <span style={{ color: '#475569', fontWeight: 500, fontSize: '12px' }}>Diagnostics</span>
                                <Tag color={hasDiagnosticError ? "red" : "default"} style={{fontSize: '10px', lineHeight: '18px'}}>{trace.length} events</Tag>
                              </Space>
                            }
                            key="trace"
                            style={{ border: '1px solid #e5e7eb', borderRadius: '8px', background: '#fbfcfe' }}
                          >
                            <div style={{ maxHeight: '250px', overflowY: 'auto', padding: '0 4px' }}>
                              <Timeline style={{ marginTop: '12px' }}>
                                {trace.map((step, idx) => {
                                    // ... (Timeline 渲染逻辑不变) ...
                                    let color = 'blue';
                                    let icon = undefined;
                                    let textColor = '#595959';
                                    if (step.includes('FAILURE') || step.includes('Error') || step.includes('Missing')) {
                                        color = 'red'; icon = <CloseCircleOutlined />; textColor = '#ff4d4f';
                                    } else if (step.includes('SUCCESS') || step.includes('Locked')) {
                                        color = 'green'; icon = <CheckCircleOutlined />; textColor = '#389e0d';
                                    }
                                    const timeMatch = step.match(/^\[(.*?)\]/);
                                    const timeStr = timeMatch ? timeMatch[0] : '';
                                    const contentStr = step.replace(/^\[(.*?)\]/, '').trim();
                                    return (
                                        <Timeline.Item key={idx} color={color} dot={icon}>
                                            <Space align="start" size={8} style={{ display: 'flex' }}>
                                                <span style={{ fontSize: '12px', color: '#999', minWidth: '65px', fontFamily: 'monospace' }}>{timeStr}</span>
                                                <span style={{ fontSize: '12px', color: textColor, lineHeight: 1.5 }}>{contentStr}</span>
                                            </Space>
                                        </Timeline.Item>
                                    );
                                })}
                              </Timeline>
                            </div>
                          </Panel>
                        </Collapse>
                      </div>
                    )}

                    {/* 2. 模型回复 */}
                    { msg.content }

                    {/* 3. 代码块 */}
                    <CodeBlock language={msg?.language || "python"} code={msg?.code || ""} />

                    {/* 4. 执行结果 */}
                    {result && (
                       <div style={{marginTop: 8}}>
                         <CodeBlock language={"text"} code={result} headerText={"Diagnostics Result"} defaultExpand={hasDiagnosticError} />
                       </div>
                    )}

                    {/* === 【修改 3】渲染 Summary (现在 summary 变量已定义) === */}
                    {summary && (
                        <div style={{
                            marginTop: '12px',
                            padding: '12px',
                            background: '#f6ffed',
                            border: '1px solid #b7eb8f',
                            borderRadius: '6px',
                            fontSize: '14px',
                            color: '#333'
                        }}>
                            <Space style={{marginBottom: 4, fontWeight: 600, color: '#389e0d'}}>
                               <CheckCircleOutlined />
                               <span>Analysis Conclusion</span>
                            </Space>
                            <div style={{ lineHeight: 1.6, whiteSpace: 'pre-wrap' }}>
                                {/* 去掉可能存在的 Summary: 前缀，因为标题已经写了 Conclusion */}
                                {summary.replace(/^Summary[:：]/i, '').trim()}
                            </div>
                        </div>

                    )}

                    {/* 结尾闭合标签 */}
                    </div>
                  </div>
              )
            // ... (User case 不变) ...
            case "user":
              return (
                <div className={'user'} key={msg.id || index}>
                  <div className={'user-req'}>{ msg.content }</div>
                  <Avatar className={'user-logo'} src="https://zos.alipayobjects.com/rmsportal/ODTLcjxAfvqbxHnVXCYX.png" />
                </div>
              )
          }
        })
      }
      {/* ... (Loading 不变) ... */}
      {isLoading && (
        <div className={'model'}>
          {/* 保持和上面一致的 AI 头像 */}
          <Avatar className={'model-logo'} src="https://api.dicebear.com/7.x/miniavs/svg?seed=1" />

          <div className={'model-resp'} style={{ minWidth: '240px' }}>
            {/* 顶部提示文案 */}
            <div style={{ marginBottom: '8px', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ fontSize: '13px', color: '#666', fontWeight: 500 }}>
                 Task Studio is thinking...
              </span>
              <span style={{ fontSize: '12px', color: '#999' }}>{progress}%</span>
            </div>

            {/* 渐变流光进度条 */}
            <Progress
              percent={progress}
              status="active" // 开启流光动画
              strokeColor={{
                '0%': '#108ee9',
                '100%': '#87d068',
              }}
              size="small" // 更加精致
              trailColor="#f0f0f0" // 轨道颜色
              showInfo={false} // 不显示默认的右侧百分比，我们在上面自定义了
            />

            {/* 底部小提示 (可选) */}
            <div style={{ marginTop: '4px', fontSize: '10px', color: '#bfbfbf', fontStyle: 'italic' }}>
               Preparing the response...
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export default memo(MessageList)
