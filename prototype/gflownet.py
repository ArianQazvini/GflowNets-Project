import torch
import torch.nn as nn
from torch.distributions import Categorical
from dataclasses import dataclass
from reward import gfn_reward
@dataclass
class Trajectory:
    tokens: list[int]
    log_pf: torch.Tensor
    reward: float


class GFlowNet(nn.Module):

    def __init__(
        self,
        vocab_size: int = 10,
        hidden_dim: int = 128
    ):

        super().__init__()

        self.vocab_size = vocab_size

        self.embedding = nn.Embedding(
            vocab_size + 1,
            hidden_dim
        )

        self.gru = nn.GRU(
            hidden_dim,
            hidden_dim,
            batch_first=True
        )

        self.policy = nn.Linear(
            hidden_dim,
            vocab_size
        )

        self.log_Z = nn.Parameter(
            torch.tensor(0.0)
        )

    def forward(self, tokens: torch.Tensor) -> torch.Tensor:

        embeddings = self.embedding(tokens)

        outputs, hidden = self.gru(embeddings)

        last_hidden = outputs[:, -1, :]

        logits = self.policy(last_hidden)

        return logits

    def sample_trajectory(self, max_length: int = 5) -> Trajectory:

        device = self.log_Z.device

        tokens = [self.vocab_size]

        log_probs = []

        for t in range(max_length):

            state = torch.tensor(
                [tokens],
                dtype=torch.long,
                device=device
            )

            logits = self.forward(state)

            distribution = Categorical(logits=logits)

            action = distribution.sample()

            log_prob = distribution.log_prob(action)

            log_probs.append(log_prob.squeeze(0))

            tokens.append(action.item())

        generated_tokens = tokens[1:]

        log_pf = torch.stack(log_probs).sum()

        R = gfn_reward(generated_tokens)

        return Trajectory(
            tokens=generated_tokens,
            log_pf=log_pf,
            reward=R
        )

    def trajectory_balance_loss(self,trajectory: Trajectory) -> torch.Tensor:

        log_reward = torch.log(
            torch.tensor(
                trajectory.reward,
                dtype=self.log_Z.dtype,
                device=self.log_Z.device
            )
        )

        loss = (self.log_Z + trajectory.log_pf - log_reward)**2

        return loss

    def train_step(self,optimizer: torch.optim.Optimizer,
                batch_size: int = 16,max_length: int = 5) -> dict:

        optimizer.zero_grad()

        losses = []
        rewards = []

        for _ in range(batch_size):

            trajectory = self.sample_trajectory(max_length)

            loss = self.trajectory_balance_loss(trajectory)

            losses.append(loss)

            rewards.append(trajectory.reward)

        mean_loss = torch.stack(losses).mean()

        mean_loss.backward()

        optimizer.step()

        return {
            "loss": mean_loss.item(),
            "mean_reward": sum(rewards) / batch_size,
            "log_Z": self.log_Z.item()
        }