import cv2
import mediapipe as mp
# from moge.model.v1 import MoGeModel
from moge.model.v2 import MoGeModel  # Let's try MoGe-2
import matplotlib.pyplot as plt
import parameter_get
from common.arguments import parse_args
from common.camera import *
from common.loss import *
from common.humaneva_dataset import HumanEvaDataset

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


def running(cap, MoGe_module, s_w, s_h, fl, st_ed):
    fps = 0
    start_frame, end_frame = st_ed
    all_pose = []
    all_pose_depth = []
    # --- 1. 获取视频属性并创建 VideoWriter 对象 ---
    # 获取原始视频的帧率、宽度和高度
    original_fps = cap.get(cv2.CAP_PROP_FPS)
    frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    # 定义编码器和创建 VideoWriter 对象
    # 推荐使用 MP4 (FourCC: 'mp4v' 或 'XVID'/'MJPG' 也可以, 但 'mp4v' 兼容性较好)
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

            if start_frame <= fps <= end_frame:
                image.flags.writeable = False
                image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                results = pose.process(image)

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

                pose_point = []
                pose_point_depth = []  # 节点坐标
                if results.pose_landmarks:
                    for index, landmarks in enumerate(results.pose_landmarks.landmark):
                        pose_point.append(np.array([landmarks.x, landmarks.y, landmarks.z]))
                        pixel_x, pixel_y = parameter_get.pixel_coordinates(landmarks.x, landmarks.y, image_w,
                                                                           image_h)
                        depth = img_depth[pixel_y][pixel_x] * 1500
                        pose_point_depth.append(
                            np.array(parameter_get.pixel_camera_coords(pixel_x, pixel_y, depth, fx, fy, cx, cy)))
                all_pose.append(pose_point)
                all_pose_depth.append(pose_point_depth)
                fps = fps + 1
                # --- 2. 将处理后的帧写入视频文件 ---
                out.write(image)
                # ------------------------------------
            else:
                fps = fps + 1

        cap.release()
        # --- 3. 释放 VideoWriter 对象 ---
        out.release()
        # ------------------------------------
    return all_pose, all_pose_depth


def mediapipe_to_humaneva15(mediapipe_poses_3d):
    (NOSE, LEFT_EYE_INNER, LEFT_EYE, LEFT_EYE_OUTER, RIGHT_EYE_INNER, RIGHT_EYE, RIGHT_EYE_OUTER, LEFT_EAR,
     RIGHT_EAR, MOUTH_LEFT, MOUTH_RIGHT, LEFT_SHOULDER, RIGHT_SHOULDER, LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST,
     RIGHT_WRIST, LEFT_PINKY, RIGHT_PINKY, LEFT_INDEX, RIGHT_INDEX, LEFT_THUMB, RIGHT_THUMB, LEFT_HIP, RIGHT_HIP,
     LEFT_KNEE, RIGHT_KNEE, LEFT_ANKLE, RIGHT_ANKLE, LEFT_HEEL, RIGHT_HEEL, LEFT_FOOT_INDEX, RIGHT_FOOT_INDEX) = range(
        33)

    humaneva_poses_3d = []
    # Pelvis (1) = pose.torsoDistal: 近似为左右髋部的中点 (LEFT_HIP, RIGHT_HIP)
    hip_center = (mediapipe_poses_3d[LEFT_HIP] + mediapipe_poses_3d[RIGHT_HIP]) / 2.0
    humaneva_poses_3d.append(hip_center)

    # Thorax (2) = (pose.torsoProximal + pose.headProximal) / 2
    shoulder_center = (mediapipe_poses_3d[LEFT_SHOULDER] + mediapipe_poses_3d[RIGHT_SHOULDER]) / 2.0

    # 颈部基部 (headProximal) 没有直接对应点，近似为 NOSE 和 Shoulder Center 之间 1/3 处
    neck_base_approx = shoulder_center + (mediapipe_poses_3d[NOSE] - shoulder_center) * 0.33

    # Thorax 是 (肩中心 + 颈基部) / 2
    humaneva_poses_3d.append((shoulder_center + neck_base_approx) / 2.0)

    # ----------------------------------------------------------------------
    # 2. 左臂 (L_Shoulder, L_Elbow, L_Wrist)
    # ----------------------------------------------------------------------
    humaneva_poses_3d.append(mediapipe_poses_3d[LEFT_SHOULDER])
    humaneva_poses_3d.append(mediapipe_poses_3d[LEFT_ELBOW])
    humaneva_poses_3d.append(mediapipe_poses_3d[LEFT_WRIST])

    # ----------------------------------------------------------------------
    # 3. 右臂 (R_Shoulder, R_Elbow, R_Wrist)
    # ----------------------------------------------------------------------
    humaneva_poses_3d.append(mediapipe_poses_3d[RIGHT_SHOULDER])
    humaneva_poses_3d.append(mediapipe_poses_3d[RIGHT_ELBOW])
    humaneva_poses_3d.append(mediapipe_poses_3d[RIGHT_WRIST])

    # ----------------------------------------------------------------------
    # 4. 左腿 (L_Hip, L_Knee, L_Ankle)
    # ----------------------------------------------------------------------
    humaneva_poses_3d.append(mediapipe_poses_3d[LEFT_HIP])
    humaneva_poses_3d.append(mediapipe_poses_3d[LEFT_KNEE])
    humaneva_poses_3d.append(mediapipe_poses_3d[LEFT_ANKLE])

    # ----------------------------------------------------------------------
    # 5. 右腿 (R_Hip, R_Knee, R_Ankle)
    # ----------------------------------------------------------------------
    humaneva_poses_3d.append(mediapipe_poses_3d[RIGHT_HIP])
    humaneva_poses_3d.append(mediapipe_poses_3d[RIGHT_KNEE])
    humaneva_poses_3d.append(mediapipe_poses_3d[RIGHT_ANKLE])

    # Head (15) = pose.headDistal: 近似为 NOSE 点
    humaneva_poses_3d.append(mediapipe_poses_3d[NOSE])

    return humaneva_poses_3d


def calculate_mpjpe(predicted: np.ndarray, target: np.ndarray) -> np.ndarray:
    """
    计算每帧的 Mean Per Joint Position Error (MPJPE)。

    Args:
        predicted (np.ndarray): 预测姿态 (N_frames, N_joints, 3)。
        target (np.ndarray): 真值姿态 (N_frames, N_joints, 3)。

    Returns:
        np.ndarray: 每帧的平均关节位置误差序列 (N_frames, )。
    """
    # 计算每个关节的位置误差 (欧氏距离)
    per_joint_error = np.linalg.norm(predicted - target, axis=-1)  # 形状: (N_frames, N_joints)

    # 对每个关节的误差求平均，得到每帧的 MPJPE
    mpjpe_per_frame = np.mean(per_joint_error, axis=-1)  # 形状: (N_frames, )

    return mpjpe_per_frame


def procrustes_alignment(predicted: np.ndarray, target: np.ndarray) -> float:
    """
    执行 Procrustes 对齐并返回 P-MPJPE。

    此函数使用了简化版的 Procrustes 分析，计算最优旋转和平移。
    (注意：如果需要缩放，应使用 scipy.linalg.orthogonal_procrustes，但此处仅考虑刚性变换)

    Args:
        predicted (np.ndarray): 单帧预测姿态 (N_joints, 3)。
        target (np.ndarray): 单帧真值姿态 (N_joints, 3)。

    Returns:
        float: P-MPJPE (Procrustes 对齐后的 MPJPE)。
    """
    # 根对齐 (确保数据是相对于根关节的)
    pred_root_aligned = predicted - predicted.mean(axis=0)
    target_root_aligned = target - target.mean(axis=0)

    # 计算最优旋转 R
    U, _, Vt = np.linalg.svd(pred_root_aligned.T @ target_root_aligned)
    R = Vt.T @ U.T

    # 调整 R 的行列式为 1 以确保是纯旋转 (防止反射)
    if np.linalg.det(R) < 0:
        Vt[-1, :] *= -1
        R = Vt.T @ U.T

    # 对齐预测姿态
    predicted_aligned = pred_root_aligned @ R

    # 计算 P-MPJPE
    p_mpjpe = np.mean(np.linalg.norm(predicted_aligned - target_root_aligned, axis=-1))

    return p_mpjpe


def evaluate_and_plot_errors(pred_pose_np, real_pose_np):
    """
    计算 MPJPE 和 P-MPJPE，并绘制误差散点图。

    Args:
        pred_pose_np (np.ndarray): 预测坐标数组，形状必须为 (N_frames, 15, 3)。
        real_pose_np (np.ndarray): 真实坐标数组，形状必须为 (N_frames, 15, 3)。
        title (str): 图表标题。
    """

    # 1. 数据验证与参数提取
    # 验证形状是否符合要求 (N_frames, 15, 3)
    N_frames = pred_pose_np.shape[0]

    if N_frames == 0:
        print("错误：输入数组为空。")
        return
    # 2. 计算误差序列
    mpjpe_sequence = calculate_mpjpe(pred_pose_np, real_pose_np)
    p_mpjpe_sequence = np.zeros(N_frames)
    for i in range(N_frames):
        p_mpjpe_sequence[i] = procrustes_alignment(pred_pose_np[i], real_pose_np[i])

    # 3. 结果总结
    overall_mpjpe = np.mean(mpjpe_sequence) / 100
    overall_p_mpjpe = np.mean(p_mpjpe_sequence) / 100

    print("\n--- 评估结果 ---")
    print(f"总平均 MPJPE : {overall_mpjpe:.4f} cm")
    print(f"总平均 P-MPJPE: {overall_p_mpjpe:.4f} cm")
    print(f"最大 MPJPE : {np.max(mpjpe_sequence)/ 100:.4f} cm")
    print(f"最大 P-MPJPE : {np.max(p_mpjpe_sequence)/ 100:.4f} cm")
    print(f"最小 MPJPE : {np.min(mpjpe_sequence)/ 100:.4f} cm")
    print(f"最小 P-MPJPE : {np.min(p_mpjpe_sequence)/ 100:.4f} cm")
    print("------------------\n")
    return mpjpe_sequence / 100, p_mpjpe_sequence / 100


def plot_mpjpe_errors(mpjpe1, mpjpe2):
    N_frames = len(mpjpe1)
    time_axis = np.arange(N_frames)

    plt.figure(figsize=(14, 6))

    # 绘制 MPJPE 散点图
    plt.scatter(time_axis, mpjpe1, label='Mediapipe', s=10, alpha=0.7)
    plt.scatter(time_axis, mpjpe2, label='Mediapipe_depth', s=10, alpha=0.5)

    # 绘制平均线
    plt.axhline(np.mean(mpjpe1), color='blue', linestyle='--', linewidth=1, label=f'Avg MPJPE: {np.mean(mpjpe1):.2f}')
    plt.axhline(np.mean(mpjpe2), color='red', linestyle='--', linewidth=1, label=f'Avg MPJPE: {np.mean(mpjpe2):.2f}')

    plt.xlabel("Fps")
    plt.ylabel("Error(cm)")
    plt.legend()
    plt.grid(True, linestyle=':', alpha=0.6)
    plt.show()

def plot_pmpjpe_errors(pmpjpe1, pmpjpe2):
    N_frames = len(pmpjpe1)
    time_axis = np.arange(N_frames)

    plt.figure(figsize=(14, 6))

    # 绘制 MPJPE 散点图
    plt.scatter(time_axis, pmpjpe1, label='Mediapipe', s=10, alpha=0.7)
    plt.scatter(time_axis, pmpjpe2, label='Mediapipe_depth', s=10, alpha=0.5)

    # 绘制平均线
    plt.axhline(np.mean(pmpjpe1), color='blue', linestyle='--', linewidth=1, label=f'Avg P_MPJPE: {np.mean(pmpjpe1):.2f}')
    plt.axhline(np.mean(pmpjpe2), color='red', linestyle='--', linewidth=1, label=f'Avg P_MPJPE: {np.mean(pmpjpe2):.2f}')

    plt.xlabel("Fps")
    plt.ylabel("Error(cm)")
    plt.legend()
    plt.grid(True, linestyle=':', alpha=0.6)
    plt.show()

if __name__ == '__main__':
    sensor_w = 8.8  # 相机传感器宽度（毫米）
    sensor_h = 6.6  # 相机传感器高度（毫米）
    focal = 35  # 镜头焦段（毫米）

    MoGe_module = MoGeV2()
    target_action = 'Walking'
    target_camera = 'C1'
    target_sub = 'S1'
    video_device = cv2.VideoCapture(r"D:\programs\dataset\pose\HumanEvaI\S1\Image_Data\Walking_1_(C1).avi")
    st_ed = (590, 1202)  # S1(590, 1202) S2(438, 875) S3(448, 938)
    all_pose, all_pose_depth = running(video_device, MoGe_module, sensor_w, sensor_h, focal, st_ed)
    pose_pred = []
    for elem in all_pose:
        pose_pred.append(mediapipe_to_humaneva15(elem))
    pose_pred = np.array(pose_pred)
    pose_pred_depth = []
    for elem in all_pose_depth:
        pose_pred_depth.append(mediapipe_to_humaneva15(elem))
    pose_pred_depth = np.array(pose_pred_depth)/1000
    args = parse_args()
    print(args)

    dataset_path = r'D:\programs\3Dpose\data\data_3d_' + args.dataset + '.npz'
    dataset = HumanEvaDataset(dataset_path)
    for subject in dataset.subjects():
        if target_sub in subject:
            for action in dataset[subject].keys():
                if target_action in action:
                    anim = dataset[subject][action]
                    if 'positions' in anim:
                        for cam in anim['cameras']:
                            if cam['id'] == target_camera:
                                pose_real = world_to_camera(anim['positions'], R=cam['orientation'], t=cam['translation'])
                                pose_real = np.array(pose_real)
                                mpjpe1, pmpjpe1 = evaluate_and_plot_errors(pose_pred, pose_real)
                                mpjpe2, pmpjpe2 = evaluate_and_plot_errors(pose_pred_depth, pose_real)
                                plot_mpjpe_errors(mpjpe1, mpjpe2)
                                plot_pmpjpe_errors(pmpjpe1, pmpjpe2)
