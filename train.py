import torch
from gflownet import GFlowNet

torch.manual_seed(42)

gfn = GFlowNet(
    vocab_size=10,
    hidden_dim=128
)

optimizer = torch.optim.Adam(
    gfn.parameters(),
    lr=0.001
)

num_steps = 2000
batch_size = 16
max_length = 5

loss_history = []
reward_history = []
log_Z_history = []

for step in range(num_steps):

    stats = gfn.train_step(
        optimizer,
        batch_size=batch_size,
        max_length=max_length
    )

    loss_history.append(stats["loss"])
    reward_history.append(stats["mean_reward"])
    log_Z_history.append(stats["log_Z"])

    if (step + 1) % 100 == 0:

        print(
            f"Step {step + 1}/{num_steps} | "
            f"Loss: {stats['loss']:.4f} | "
            f"Reward: {stats['mean_reward']:.4f} | "
            f"Log Z: {stats['log_Z']:.4f}"
        )

torch.save(gfn.state_dict(), "gflownet.pt")