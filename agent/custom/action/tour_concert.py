import json
import re

from utils import logger

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context
from maa.pipeline import JOCR, JRecognitionType


# 6.0.0 下重复注册会抛 RuntimeError；本文件当前未被 __init__ 导入（活跃版是 tour_concert_new.py），
# 故暂注释注册，待验收通过后再决定启用/合并。
# @AgentServer.custom_action("TourConcert")
class TourConcert(CustomAction):
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        '''
        custom_param:{
        tour_count:int
        }
        默认会打完一天的四首歌，不满四首时识别是否回到主页作为中断条件
        起点：打歌界面第一首，不是也无所谓，反正打完一天或是不满一天都会中断
        '''
        try:
            params: dict = json.loads(argv.custom_action_param)
        except (TypeError, ValueError):
            logger.warning("custom_action_param 解析失败, 按默认参数处理")
            params = {}
        if not isinstance(params, dict):
            params = {}

        degree = "Feat_难度调整"
        raw_count = params.get("tour_count")
        try:
            tour_count = int(raw_count) if raw_count not in (None, "") else 1
        except (TypeError, ValueError):
            logger.warning(f"tour_count 非法({raw_count!r}), 回退为 1 轮")
            tour_count = 1
        if tour_count < 1:
            logger.warning(f"tour_count={tour_count} 无效, 回退为 1 轮")
            tour_count = 1
        for j in range(tour_count):
            image = context.tasker.controller.post_screencap().wait().get()
            key ="巡演_custom启动"
            #巡演界面识别
            reco = context.run_recognition(key, image)
            if reco is not None and reco.hit:
                logger.info(f"即将开始第{j+1}轮巡演打歌...")
            else:
                logger.warning(f"识别失败, 不在巡演选歌界面，即将终止巡演打歌进程...")
                return CustomAction.RunResult(success=True)
            
            for i in range(4):
                if context.tasker.stopping:
                    logger.info("检测到停止任务, 开始退出agent")
                    return CustomAction.RunResult(success=False)
                
                nodes=context.run_task(degree).nodes
                flag=self.Check_Completed(nodes,"Feat_难度调整_End")                
                if not flag :
                    logger.warning(f"难度调整失败，即将终止巡演打歌进程...")
                    return CustomAction.RunResult(success=True)
                #如果启用了自动，check自动调整成功
                if self.Check_Completed(nodes,"Feat_Check自动") and not self.Check_Completed(nodes,"Feat_Check自动_End"):
                    logger.warning(f"自动打歌启用失败，即将终止巡演打歌进程...")
                    return CustomAction.RunResult(success=True)
                
                context.run_task("Feat_编队调整",
                    {"调整_寻找目标编队":
                    {
                        "next":f"for_编队调整_巡演{i+1}"             
                        }
                    }
                )
                #所有的都需要失败信息
                if i==3:#如果中途开始，BP调整会出现给最后一首歌选3的情况（因为没有建立对映）
                    flag=context.run_task("Feat_巡演BP调整").nodes#interface中修改切10的enable                 
                else:
                    flag=context.run_task("Feat_巡演BP调整_切3").nodes#interface中修改其中关于BP回复的选项
                
                if(self.Check_Completed(flag,"终止巡演进程")):
                     return CustomAction.RunResult(success=True)
                
                #调完bp，开始打歌了

                image = context.tasker.controller.post_screencap().wait().get()
                key ="Feat_开始演唱会"

                reco = context.run_recognition(key, image)
                if reco is not None and reco.hit:
                    logger.info(f"即将开始第{j+1}轮，第{i+1}次打歌...")
                    tour_check=context.run_task(key).nodes
                else:
                    logger.warning(f"识别打歌入口失败, 即将终止巡演打歌进程...")
                    return CustomAction.RunResult(success=True)
                
                if self.Check_Completed(tour_check,"Feat_BP回复") and not self.Check_Completed(tour_check,"Feat_BP回复_End"):
                    #使用了BP回复但没有进入end
                    logger.info(f"BP回复失败，即将终止巡演打歌进程...")
                    return CustomAction.RunResult(success=True)
                
                elif self.Check_Completed(tour_check,"Flag_TourMap"):
                    logger.info(f"已回到巡演地图，第{j+1}轮巡演打歌结束...")
                    break

                logger.info(f"第{j+1}轮巡演，第{i+1}次打歌结束...")
            
            context.run_task("Entry_巡演后领取星光奖励")
            if j<tour_count-1:context.run_task("Entry_TourMap",pipeline_override=
                                                {
                                                    "巡演_custom启动":{
                                                        "action": "DoNothing"
                                                        }
                                                    }
                                                )
                #回到循环开始时状态(巡演打歌界面)
        return CustomAction.RunResult(success=True)

    def tour_task(
        self,
        context: Context,
        roi: tuple[int, int, int, int],
        tasks: dict[str, str],
    ) -> str | None:
        '''
        巡演过程中的通用任务分流入口（框架）。

        在指定 roi 内做一次 OCR，把识别到的文本与 tasks 的 key（正则）逐一匹配，
        命中即通过 context.run_task 启动对应的 entry 工作流，并返回该 entry 名；
        未命中返回 None。

        Args:
            context: 当前任务上下文（由 run() 传入）。
            roi: OCR 识别区域 (x, y, w, h)，与 pipeline 的 roi 同语义（左上角为原点）。
            tasks: {识别内容正则: 工作流 entry 节点名} 的映射，按字典插入顺序优先匹配（先匹配先触发）。

        Returns:
            命中的 entry 节点名；未命中返回 None。
        '''
        image = context.tasker.controller.post_screencap().wait().get()

        reco = context.run_recognition_direct(
            JRecognitionType.OCR,
            JOCR(roi=tuple(roi)),
            image,
        )
        if reco is None or not reco.hit:
            logger.info("tour_task: roi 内未识别到任何文本")
            return None

        for result in reco.filtered_results:
            text = getattr(result, "text", "")
            if not text:
                continue
            for pattern, entry in tasks.items():
                if re.search(pattern, text):
                    logger.info(f"tour_task: 命中「{pattern}」，启动工作流 {entry}")
                    context.run_task(entry)
                    return entry

        texts = [getattr(r, "text", "") for r in reco.filtered_results]
        logger.info(f"tour_task: 未匹配到任何任务，识别文本={texts}")
        return None

    def Check_Completed(self,run_detail,completed_node):
        '''
        Args:
            run_detail:[NodeDetail(...), NodeDetail(...), ...],run_task.nodes获取到的结构体数据
            completed_node:string 用来判断task成功与否的关键node的名字,并不一定是最后的node
        Returns:
            bool completed为true则返回true
        '''
        
        if not run_detail:
            return False
        
        found = False

        for node in run_detail:
            if node.name == completed_node:
                if  node.completed:
                    return True
                else:
                    return False
        
        return found      

        