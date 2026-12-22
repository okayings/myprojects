import torch
from torchvision import models, transforms
from torchvision.models.swin_transformer import swin_b, Swin_B_Weights
model = models.wide_resnet50_2(pretrained=True)