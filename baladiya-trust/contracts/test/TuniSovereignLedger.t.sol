// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../TuniSovereignLedger.sol";

interface Vm {
    function prank(address) external;
    function expectRevert(bytes calldata) external;
}

/// @notice Self-contained Foundry tests (no forge-std dependency required).
contract TuniSovereignLedgerTest {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    TuniSovereignLedger private ledger;

    address private constant ANCHOR = address(0xB0B);
    address private constant STRANGER = address(0xBAD);

    bytes32 private constant COMMITMENT = keccak256("settlement-1");

    function setUp() public {
        // This test contract is the deployer and therefore the initial admin.
        ledger = new TuniSovereignLedger();
        ledger.grantRole(ledger.ANCHOR_ROLE(), ANCHOR);
    }

    function testDeployerHasAdminAndAnchorRoles() public view {
        require(ledger.hasRole(ledger.DEFAULT_ADMIN_ROLE(), address(this)), "deployer lacks admin role");
        require(ledger.hasRole(ledger.ANCHOR_ROLE(), address(this)), "deployer lacks anchor role");
        require(ledger.hasRole(ledger.ANCHOR_ROLE(), ANCHOR), "anchor lacks anchor role");
        require(!ledger.hasRole(ledger.ANCHOR_ROLE(), STRANGER), "stranger has anchor role");
    }

    function testUnauthorizedAnchorReverts() public {
        vm.prank(STRANGER);
        vm.expectRevert(bytes("AccessControl: account lacks role"));
        ledger.anchorSettlement(COMMITMENT, "Kasserine", "thread-1", 10, 100);
    }

    function testAuthorizedAnchorStoresCommitment() public {
        vm.prank(ANCHOR);
        ledger.anchorSettlement(COMMITMENT, "Kasserine", "thread-1", 10, 100);

        (
            bytes32 commitmentHash,
            string memory governorate,
            string memory threadId,
            uint256 allocatedUnits,
            uint256 maxQuotaUnits,
            uint256 timestamp,
            address verifier
        ) = ledger.settlements(COMMITMENT);
        require(commitmentHash == COMMITMENT, "commitment mismatch");
        require(keccak256(bytes(governorate)) == keccak256(bytes("Kasserine")), "governorate mismatch");
        require(keccak256(bytes(threadId)) == keccak256(bytes("thread-1")), "thread mismatch");
        require(allocatedUnits == 10, "allocated mismatch");
        require(maxQuotaUnits == 100, "quota mismatch");
        require(timestamp != 0, "timestamp not set");
        require(verifier == ANCHOR, "verifier mismatch");
        require(ledger.settlementHashes(0) == COMMITMENT, "settlement not indexed");
    }

    function testDuplicateAnchorReverts() public {
        vm.prank(ANCHOR);
        ledger.anchorSettlement(COMMITMENT, "Kasserine", "thread-1", 10, 100);

        vm.prank(ANCHOR);
        vm.expectRevert(bytes("Commitment already anchored"));
        ledger.anchorSettlement(COMMITMENT, "Kasserine", "thread-1", 10, 100);
    }

    function testOverQuotaAnchorReverts() public {
        vm.prank(ANCHOR);
        vm.expectRevert(bytes("Quota breach rejected by smart contract"));
        ledger.anchorSettlement(COMMITMENT, "Kasserine", "thread-1", 101, 100);
    }

    function testStrangerCannotGrantAnchorRole() public {
        address attacker = address(0xE11E);
        bytes32 anchorRole = ledger.ANCHOR_ROLE();
        vm.prank(STRANGER);
        vm.expectRevert(bytes("AccessControl: account lacks role"));
        ledger.grantRole(anchorRole, attacker);
    }
}
