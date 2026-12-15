import math
import torch
import torch.nn as nn


class PositionalEncoding(nn.Module):
    def __init__(self, d_model: int, dropout: float = 0.1, max_len: int = 500):
        super().__init__()
        self.dropout = nn.Dropout(p=dropout)

        pe = torch.zeros(max_len, d_model)
        position = torch.arange(0, max_len, dtype=torch.float32).unsqueeze(1)
        div_term = torch.exp(
            torch.arange(0, d_model, 2, dtype=torch.float32) * (-math.log(10000.0) / d_model)
        )
        pe[:, 0::2] = torch.sin(position * div_term)
        pe[:, 1::2] = torch.cos(position * div_term)
        self.register_buffer("pe", pe.unsqueeze(0))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = x + self.pe[:, : x.size(1), :]
        return self.dropout(x)


class TranAD(nn.Module):
    """
    Two-phase self-conditioned Transformer for multivariate anomaly detection & diagnosis.
    Uses past context (t-W+1 .. t-1) to predict step t so the decoder cannot cheat via
    residual identity copying, then self-conditions Phase 2 on Phase 1 focus scores.
    """

    def __init__(
        self,
        num_feats: int,
        window_size: int = 10,
        d_model: int = 32,
        nhead: int = 4,
        ff_dim: int = 64,
        dropout: float = 0.1,
    ):
        super().__init__()
        self.num_feats = num_feats
        self.window_size = window_size
        self.d_model = d_model

        self.src_proj = nn.Linear(2 * num_feats, d_model)
        self.tgt_proj = nn.Linear(num_feats, d_model)
        self.pos_encoder = PositionalEncoding(d_model, dropout=dropout, max_len=window_size + 10)

        encoder_layer = nn.TransformerEncoderLayer(
            d_model=d_model,
            nhead=nhead,
            dim_feedforward=ff_dim,
            dropout=dropout,
            batch_first=True,
        )
        self.encoder = nn.TransformerEncoder(encoder_layer, num_layers=1)

        decoder_layer1 = nn.TransformerDecoderLayer(
            d_model=d_model,
            nhead=nhead,
            dim_feedforward=ff_dim,
            dropout=dropout,
            batch_first=True,
        )
        self.decoder1 = nn.TransformerDecoder(decoder_layer1, num_layers=1)

        decoder_layer2 = nn.TransformerDecoderLayer(
            d_model=d_model,
            nhead=nhead,
            dim_feedforward=ff_dim,
            dropout=dropout,
            batch_first=True,
        )
        self.decoder2 = nn.TransformerDecoder(decoder_layer2, num_layers=1)

        self.out_proj1 = nn.Sequential(nn.Linear(d_model, num_feats), nn.Sigmoid())
        self.out_proj2 = nn.Sequential(nn.Linear(d_model, num_feats), nn.Sigmoid())

    def encode(self, past_window: torch.Tensor, focus: torch.Tensor) -> torch.Tensor:
        x = torch.cat([past_window, focus], dim=-1)
        x = self.src_proj(x) * math.sqrt(self.d_model)
        x = self.pos_encoder(x)
        return self.encoder(x)

    def decode1(self, query: torch.Tensor, memory: torch.Tensor) -> torch.Tensor:
        tgt = self.tgt_proj(query) * math.sqrt(self.d_model)
        out = self.decoder1(tgt, memory)
        return self.out_proj1(out)

    def decode2(self, query: torch.Tensor, memory: torch.Tensor) -> torch.Tensor:
        tgt = self.tgt_proj(query) * math.sqrt(self.d_model)
        out = self.decoder2(tgt, memory)
        return self.out_proj2(out)

    def forward(self, window: torch.Tensor, target: torch.Tensor):
        """
        window: (batch, window_size, num_feats) -> [x_{t-W+1}, ..., x_t]
        target: (batch, 1, num_feats)           -> [x_t]
        Returns: (o1, o2_p2)
        """
        past_window = window[:, :-1, :]    # strictly past steps: (B, W-1, F)
        prev_step = window[:, -2:-1, :]    # last known step x_{t-1}: (B, 1, F)

        # Phase 1: Context reconstruction with zero focus
        zeros_focus = torch.zeros_like(past_window)
        memory_p1 = self.encode(past_window, zeros_focus)
        o1 = self.decode1(prev_step, memory_p1)

        # Phase 2: Self-conditioning using Phase 1 squared deviation (focus score)
        focus_step = (o1.detach() - target).pow(2)
        focus_window = focus_step.expand_as(past_window)
        memory_p2 = self.encode(past_window, focus_window)
        o2_p2 = self.decode2(prev_step, memory_p2)

        return o1, o2_p2

    @torch.no_grad()
    def anomaly_score(self, window: torch.Tensor, target: torch.Tensor):
        """
        Returns:
          per_feature_score: (batch, num_feats)
          root_cause_weights: (batch, num_feats) normalized attribution weights
        """
        o1, o2_p2 = self.forward(window, target)
        err1 = (o1 - target).pow(2).squeeze(1)
        err2 = (o2_p2 - target).pow(2).squeeze(1)
        per_feature_score = 0.5 * err1 + 0.5 * err2
        weights = per_feature_score / (per_feature_score.sum(dim=-1, keepdim=True) + 1e-8)
        return per_feature_score, weights