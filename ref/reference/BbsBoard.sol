// SPDX-License-Identifier: LicenseRef-MITNCO-1.0
pragma solidity ^0.8.26;

/// @title BbsBoard — one immutable event-log board per contract (prototype, NOT deployed)
/// @notice Posts exist only as event logs; no post storage. payload is
///         abi.encode(string name, string subject, string body), capped 2048 bytes.
///         gateMode: 0=open (/random/), 1=sysop only (/ann/, founder/multisig),
///         2=seat-gated (/gov/, citizens' /cellar/): seatToken.balanceOf >= minSeat.
///         Moderation is display-layer only; the record is undeletable by design.
contract BbsBoard {
    event Post(address indexed author, bytes32 indexed thread, bytes payload);

    bytes32 public immutable boardId;
    uint256 public immutable gateMode;
    address public immutable sysop;
    address public immutable seatToken;
    uint256 public immutable minSeat;
    uint256 public immutable cooldown;
    mapping(address => uint256) public lastPostAt;

    constructor(bytes32 boardId_, uint256 gateMode_, address sysop_, address seatToken_,
        uint256 minSeat_, uint256 cooldown_) {
        require(gateMode_ <= 2, "gate");
        require(cooldown_ <= type(uint64).max, "cooldown");
        if (gateMode_ == 1) require(sysop_ != address(0), "sysop");
        if (gateMode_ == 2) require(seatToken_ != address(0) && minSeat_ > 0, "seat");
        boardId = boardId_; gateMode = gateMode_; sysop = sysop_;
        seatToken = seatToken_; minSeat = minSeat_; cooldown = cooldown_;
    }

    function post(bytes32 thread, bytes calldata payload) external {
        require(payload.length > 0 && payload.length <= 2048, "size");
        if (gateMode == 1) require(msg.sender == sysop, "sysop only");
        else if (gateMode == 2) {
            (bool ok, bytes memory r) = seatToken.staticcall(
                abi.encodeWithSignature("balanceOf(address)", msg.sender));
            require(ok && r.length >= 32 && abi.decode(r, (uint256)) >= minSeat, "seat required");
        }
        if (cooldown > 0) {
            require(block.timestamp >= lastPostAt[msg.sender] + cooldown, "cooldown");
            lastPostAt[msg.sender] = block.timestamp;
        }
        emit Post(msg.sender, thread, payload);
    }
}
