import cv2
import torch
import numpy as np
import mediapipe as mp
# from moge.model.v1 import MoGeModel
from moge.model.v2 import MoGeModel  # Let's try MoGe-2
import matplotlib.pyplot as plt
import time
import math
import parameter_get

mp_drawing = mp.solutions.drawing_utils
mp_drawing_styles = mp.solutions.drawing_styles
mp_pose = mp.solutions.pose

colorclass = plt.cm.ScalarMappable(cmap='jet')
colors = colorclass.to_rgba(np.linspace(0, 1, int(33)))
colormap = (colors[:, 0:3])


class MoGeV2:
    def __init__(self,
                 model_label="MoGeV2small",
                 device=torch.device("cuda")):
        self.model_label = model_label
        self.device = device
        if self.model_label == "MoGeV2small":
            self.model = MoGeModel.from_pretrained(r"D:\programs\3Dpose\MoGe\pth\model_small.pt").to(self.device)
            self.model.eval()

    def MoGeV2_output(self, test_image):
        """
                `output` has keys "points", "depth", "mask", "normal" (optional) and "intrinsics",
                The maps are in the same size as the input image.
                {
                    "points": (H, W, 3),    # point map in OpenCV camera coordinate system (x right, y down, z forward).
                    "depth": (H, W),        # depth map
                    "normal": (H, W, 3)     # normal map in OpenCV camera coordinate system. (available for MoGe-2-normal)
                    "mask": (H, W),         # a binary mask for valid pixels.
                    "intrinsics": (3, 3),   # normalized camera intrinsics
                }
                """
        # Read the input image and convert to tensor (3, H, W) with RGB values normalized to [0, 1]
        input_image = torch.tensor(test_image / 255, dtype=torch.float32, device=self.device).permute(2, 0, 1)
        with torch.no_grad():
            output = self.model.infer(input_image)

        return output


def running(cap, MoGe_module, ct, s_w, s_h, fl):
    # 获取视频帧率
    fps = cap.get(cv2.CAP_PROP_FPS)
    if fps == 0:  # 如果是摄像头，设置默认帧率
        fps = 60.0

    dt = ct - 1
    times = 0
    start_time = 0
    left_heel_y = []
    right_heel_y = []
    left_foot_y = []
    right_foot_y = []
    # --- 1. 获取视频属性并创建 VideoWriter 对象 ---
    # 获取原始视频的帧率、宽度和高度
    original_fps = cap.get(cv2.CAP_PROP_FPS)
    frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    # 定义编码器和创建 VideoWriter 对象
    # 推荐使用 MP4 (FourCC: 'mp4v' 或 'XVID'/'MJPG' 也可以, 但 'mp4v' 兼容性较好)
    # "D:\programs\3Dpose\test.mp4" "D:\programs\3Dpose\output.mp4"
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    out = cv2.VideoWriter(r"D:\programs\3Dpose\output.mp4", fourcc, original_fps, (frame_width, frame_height))
    with mp_pose.Pose(
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5,
            model_complexity=1) as pose:

        while cap.isOpened():
            success, image = cap.read()

            if not success:
                print("Ignoring empty camera frame.")
                break  # If loading a video, use 'break' instead of 'continue'.

            image.flags.writeable = False
            image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
            dt = dt + 1
            results = pose.process(image)
            if dt % ct == 0:
                output = MoGe_module.MoGeV2_output(image)
                img_depth = output['depth'].cpu().numpy()

            image_h, image_w, _ = image.shape
            # 图像中心坐标
            cx = image_w / 2
            cy = image_h / 2

            # 计算像素焦距
            fx = fl * image_w / s_w
            fy = fl * image_h / s_h

            # 画图
            image.flags.writeable = True
            image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)

            mp_drawing.draw_landmarks(
                image,
                results.pose_landmarks,
                mp_pose.POSE_CONNECTIONS,
                landmark_drawing_spec=mp_drawing_styles
                .get_default_pose_landmarks_style())

            if dt % ct == 0:
                pose_point_calculate = []  # 需要计算的节点坐标
            pose_point = []  # 节点坐标
            if results.pose_landmarks:
                for index, landmarks in enumerate(results.pose_landmarks.landmark):
                    if dt % ct == 0:
                        try:
                            pixel_x, pixel_y = parameter_get.pixel_coordinates(landmarks.x, landmarks.y, image_w,
                                                                               image_h)
                            depth = img_depth[pixel_y][pixel_x] * 1000
                            pose_point_calculate.append(
                                np.array(parameter_get.pixel_camera_coords(pixel_x, pixel_y, depth, fx, fy, cx, cy)))
                            pose_point.append(np.array([landmarks.x, landmarks.y, landmarks.z]))

                        except:
                            pose_point.append(np.array([landmarks.x, landmarks.y, landmarks.z]))
                    else:
                        pose_point.append(np.array([landmarks.x, landmarks.y, landmarks.z]))

                if dt == ct:
                    try:
                        z1 = pose_point_calculate[29][2]
                        z2 = pose_point_calculate[30][2]
                        z3 = pose_point_calculate[31][2]
                        z4 = pose_point_calculate[32][2]
                    except:
                        z1 = z2 = z3 = z4 = 0

                left_heel_y.append((pose_point[29][1] - cy) * z1 / fy)
                right_heel_y.append((pose_point[30][1] - cy) * z2 / fy)
                left_foot_y.append((pose_point[31][1] - cy) * z3 / fy)
                right_foot_y.append((pose_point[32][1] - cy) * z4 / fy)

                # if need_calculate:
                #     need_calculate = False
                #     dict_angles = parameter_get.landmark_to_angle(pose_point_calculate)  # 所有计算的角度字典
                #     dict_distances = parameter_get.landmark_to_distance(pose_point_calculate)  # 所有计算的距离字典

                # 150帧计算一次步态数据
                if (dt - ct) % 150 == 0 and dt != ct:
                    sp, start_time, get_dict = parameter_get.realtime_analysis(left_heel_y, right_heel_y, left_foot_y,
                                                                               right_foot_y, 150, 150 / fps, start_time)
                    if sp is not False:
                        left_heel_y = left_heel_y[sp:]
                        right_heel_y = right_heel_y[sp:]
                        left_foot_y = left_foot_y[sp:]
                        right_foot_y = right_foot_y[sp:]

                # 输出距离
                # cv2.putText(image, "LHip_angle {0:.2f}".format(dict_angles["LHip_angle"]), (80, 50),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                # cv2.putText(image, "RHip_angle {0:.2f}".format(dict_angles["RHip_angle"]), (80, 50 + 30),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                #
                # cv2.putText(image, "LAnkle_angle {0:.2f}".format(dict_angles["LAnkle_angle"]), (80, 50 + 60),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                # cv2.putText(image, "RAnkle_angle {0:.2f}".format(dict_angles["RAnkle_angle"]), (80, 50 + 90),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                #
                # cv2.putText(image, "LShouderX_angle {0:.2f}".format(dict_angles["LShouderX_angle"]), (80, 50 + 120),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                # cv2.putText(image, "RShouderX_angle {0:.2f}".format(dict_angles["RShouderX_angle"]), (80, 50 + 150),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                #
                # cv2.putText(image, "LShouderY_angle {0:.2f}".format(dict_angles["LShouderY_angle"]), (80, 50 + 180),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                # cv2.putText(image, "RShouderY_angle {0:.2f}".format(dict_angles["RShouderY_angle"]), (80, 50 + 210),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                #
                # cv2.putText(image, "LWrist_angle {0:.2f}".format(dict_angles["LWrist_angle"]), (80, 50 + 240),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                # cv2.putText(image, "RWrist_angle {0:.2f}".format(dict_angles["RWrist_angle"]), (80, 50 + 270),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                # # 输出距离
                # cv2.putText(image, "Heel Distance {0:.2f}".format(dict_distances["distance_heel"]), (80, 50 + 300),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
                # cv2.putText(image, "Foot Distance {0:.2f}".format(dict_distances["distance_foot"]), (80, 50 + 330),
                #             cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 3)
            # --- 2. 将处理后的帧写入视频文件 ---
            out.write(image)
            # ------------------------------------
            cv2.imshow('MediaPipe Pose', image)
            if cv2.waitKey(1) & 0xFF == 27:
                break

        cap.release()
        # --- 3. 释放 VideoWriter 对象 ---
        out.release()

if __name__ == '__main__':
    calculate_time = 10000  # 计算频次/s

    sensor_w = 3.6  # 相机传感器宽度（毫米）
    sensor_h = 2.7  # 相机传感器高度（毫米）
    focal = 35  # 镜头焦段（毫米）

    MoGe_module = MoGeV2()
    video_device = cv2.VideoCapture(r"D:\programs\3Dpose\test_1.mp4")
    # video_device = cv2.VideoCapture(0)  # 摄像头设备

    running(video_device, MoGe_module, calculate_time, sensor_w, sensor_h, focal)
